# ssh-test.rb - log in to ONE device the way Oxidized does, and say exactly what happened.
# install.sh --test NAME runs it (as root, because it reads the login from Oxidized's config).
#
# Oxidized hides some SSH errors (a dropped connection, a timeout) at its quietest log level,
# so the backup table only says "no_connection". This prints the real reason, the crypto the
# device offered and what was agreed. It never prints the password or the enable secret.
#
# License: GPL-3.0, Dire Wolf Security.
require 'yaml'
require 'logger'
require 'stringio'
require 'net/ssh'

home = ENV['OX_HOME'] || '/var/lib/oxidized'
name = ARGV[0] || abort('usage: ssh-test.rb DEVICE-NAME')

config = YAML.unsafe_load(File.read(File.join(home, 'config')))
line = File.readlines(File.join(home, 'router.db')).map(&:strip).find do |l|
  !l.start_with?('#') && l.split(',')[0] == name
end
abort "No device called #{name} in #{home}/router.db" unless line
dev_name, ip, model, group, port = line.split(',')

# The same order Oxidized uses: the group's settings win over the ones for every device.
vars = (config['vars'] || {}).dup
username = config['username']
password = config['password']
group_cfg = (config['groups'] || {})[group]
if group_cfg
  username = group_cfg['username'] || username
  password = group_cfg['password'] || password
  vars.merge!(group_cfg['vars'] || {})
end

def list(text)
  text.to_s.split(/,\s*/)
end

puts "   device:  #{dev_name} (#{model}, group #{group}) at #{ip}:#{port || 22}"
puts "   login:   #{username} (password #{password.to_s.empty? ? 'NOT SET' : 'set'}, " \
     "enable secret #{vars['enable'] ? 'set' : 'none'})"

# Net::SSH's own log, kept in memory, so we can show what the device offered.
log = StringIO.new
logger = Logger.new(log)
logger.level = Logger::DEBUG

opts = {
  port: (port || 22).to_i,
  password: password,
  timeout: 20,
  verify_host_key: :never,
  append_all_supported_algorithms: true,
  auth_methods: %w[none publickey password],
  number_of_password_prompts: 0,
  non_interactive: true,
  logger: logger,
  verbose: :debug
}
opts[:kex] = list(vars['ssh_kex']) if vars['ssh_kex']
opts[:encryption] = list(vars['ssh_encryption']) if vars['ssh_encryption']
opts[:host_key] = list(vars['ssh_host_key']) if vars['ssh_host_key']
opts[:hmac] = list(vars['ssh_hmac']) if vars['ssh_hmac']

# Open a shell like Oxidized does and look at the prompt. "#" = already privileged, ">" = needs
# "enable". Oxidized types "enable" whenever an enable secret is set, then waits for "Password:".
# At "#" that prompt never comes, the backup times out, and the table says "no_connection".
def check_prompt(ssh, vars)
  text = String.new('')
  channel = ssh.open_channel do |ch|
    ch.request_pty(term: 'vt100') do |_c, ok|
      ch.send_channel_request('shell') if ok
    end
    ch.on_data { |_c, data| text << data }
  end
  deadline = Time.now + 15
  ssh.loop(0.2) { Time.now < deadline && text !~ /[#>]\s?\z/ }
  channel.close
  prompt = text.lines.last.to_s.strip
  has_enable = vars['enable'] && vars['enable'] != ''
  if prompt.end_with?('#')
    puts "   prompt: #{prompt}  (already privileged: no enable secret needed)"
    if has_enable
      puts '   FAIL    an enable secret is set, but the login lands at "#". Oxidized types "enable" and'
      puts '           waits for a password prompt that never comes, then gives up (no_connection).'
      puts '           Fix: sudo bash install.sh --login   and press Enter at the enable secret.'
      return 1
    end
  elsif prompt.end_with?('>')
    puts "   prompt: #{prompt}  (not privileged: Oxidized types \"enable\")"
    unless has_enable
      puts '   FAIL    no enable secret is set, but the login lands at ">". Oxidized can\'t see the config.'
      puts '           Fix: sudo bash install.sh --login   and give the enable secret.'
      return 1
    end
  else
    puts "   WAIT    no prompt seen in 15 seconds (last text: #{prompt[0, 60].inspect})"
    return 1
  end
  0
end

result = 0
ssh_error = false
begin
  Net::SSH.start(ip, username, opts) do |ssh|
    banner = ssh.transport.server_version.version
    puts "   ok      logged in. The device says: #{banner}"
    algos = ssh.transport.algorithms
    puts "   agreed: kex #{algos.kex}, host key #{algos.host_key}, cipher #{algos.encryption_server}, " \
         "mac #{algos.hmac_server}"
    result = check_prompt(ssh, vars)
  end
rescue Net::SSH::AuthenticationFailed
  puts '   FAIL    the device refused the username or password. Run: sudo bash install.sh --login' +
       (group_cfg ? " #{group}" : '')
  result = 1
  ssh_error = true
rescue StandardError => e
  puts "   FAIL    #{e.class}: #{e.message}"
  result = 1
  ssh_error = true
end

# On a failure, show the last steps of the SSH conversation from Net::SSH's own log, so you can
# see where it stopped (version, algorithms, key exchange, login). Net::SSH never logs passwords.
if ssh_error
  steps = log.string.lines.map { |l| l.split(' -- ', 2).last.to_s.strip }
  steps = steps.reject { |l| l.start_with?('socket[') || l.empty? }
  unless steps.empty?
    puts
    puts '   Last steps of the SSH conversation:'
    steps.last(10).each { |l| puts '     ' + l.sub(/^[\w.]+\[\h+\]: /, '')[0, 150] }
  end
end
exit result

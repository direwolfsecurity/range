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

result = 0
begin
  Net::SSH.start(ip, username, opts) do |ssh|
    banner = ssh.transport.server_version.version
    puts "   ok      logged in. The device says: #{banner}"
    algos = ssh.transport.algorithms
    puts "   agreed: kex #{algos.kex}, host key #{algos.host_key}, cipher #{algos.encryption_server}, " \
         "mac #{algos.hmac_server}"
  end
rescue Net::SSH::AuthenticationFailed
  puts '   FAIL    the device refused the username or password. Run: sudo bash install.sh --login' +
       (group_cfg ? " #{group}" : '')
  result = 1
rescue StandardError => e
  puts "   FAIL    #{e.class}: #{e.message}"
  result = 1
end

# On a failure, show the last steps of the SSH conversation from Net::SSH's own log, so you can
# see where it stopped (version, algorithms, key exchange, login). Net::SSH never logs passwords.
if result != 0
  steps = log.string.lines.map { |l| l.split(' -- ', 2).last.to_s.strip }
  steps = steps.reject { |l| l.start_with?('socket[') || l.empty? }
  unless steps.empty?
    puts
    puts '   Last steps of the SSH conversation:'
    steps.last(10).each { |l| puts '     ' + l.sub(/^[\w.]+\[\h+\]: /, '')[0, 150] }
  end
end
exit result

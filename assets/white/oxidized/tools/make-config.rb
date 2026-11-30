# make-config.rb - writes Oxidized's config file. install.sh runs it; you do not need to.
#
# Settings come in as environment variables (OX_*), set by install.sh from oxidized.conf.
# Device logins (install.sh --login [GROUP]):
#   - OX_NEW_USER / OX_NEW_PASSWORD / OX_NEW_ENABLE set: save them, for every device
#     (OX_LOGIN_GROUP empty) or for one group of devices (for example "firepower").
#   - not set: keep the logins in the config file that is there now.
# The file is written with mode 600 (only its owner can read it), because it holds the login.
#
# License: GPL-3.0, Dire Wolf Security.
require 'yaml'

def setting(name)
  value = ENV[name]
  abort "make-config.rb: #{name} is not set" if value.nil? || value.empty?
  value
end

home = setting('OX_HOME')
path = File.join(home, 'config')

# Keep the login that is already there, unless new values were given.
old = {}
if File.exist?(path)
  old = YAML.unsafe_load(File.read(path)) || {}
end
old_vars = old['vars'] || {}
username = old['username'] || setting('OX_USER')
password = old['password'] || ''
enable = old_vars['enable'] || ''
groups = old['groups'] || {}

# A new login for every device, or for one group.
login_group = ENV['OX_LOGIN_GROUP'].to_s
if ENV['OX_NEW_PASSWORD']
  if login_group.empty?
    username = ENV['OX_NEW_USER'] || username
    password = ENV['OX_NEW_PASSWORD']
    enable = ENV['OX_NEW_ENABLE'] || ''
  else
    group = { 'username' => ENV['OX_NEW_USER'] || username, 'password' => ENV['OX_NEW_PASSWORD'] }
    group_enable = ENV['OX_NEW_ENABLE'].to_s
    # No enable secret for this group: false, so the one for every device is not used here.
    group['vars'] = { 'enable' => group_enable.empty? ? false : group_enable }
    groups[login_group] = group
  end
end

config = {
  'username' => username,
  'password' => password,
  'model' => 'ios',
  'resolve_dns' => false,
  'interval' => setting('OX_INTERVAL').to_i,
  'debug' => false,
  'threads' => 4,
  'timeout' => 30,
  'retries' => 2,
  # "Back up now" from the API runs the job straight away.
  'next_adds_job' => true,
  'prompt' => /^([\w.@-]+[#>]\s?)$/,
  # Groups with their own login (install.sh --login GROUP).
  'groups' => groups,
  'vars' => {
    'remove_secret' => setting('OX_REMOVE_SECRETS') == 'true',
    # The range's Cisco gear is old and only speaks old SSH crypto.
    # Newer devices pick the modern choices from the same lists.
    'ssh_kex' => 'ecdh-sha2-nistp256, diffie-hellman-group14-sha256, ' \
                 'diffie-hellman-group14-sha1, diffie-hellman-group-exchange-sha1, ' \
                 'diffie-hellman-group1-sha1',
    'ssh_host_key' => 'rsa-sha2-512, rsa-sha2-256, ecdsa-sha2-nistp256, ssh-rsa',
    'ssh_encryption' => 'aes256-ctr, aes128-ctr, aes256-cbc, aes128-cbc',
    'ssh_hmac' => 'hmac-sha2-256, hmac-sha1'
  },
  'input' => {
    'default' => 'ssh',
    'debug' => false,
    # Do not stop when a device's SSH key changes (the gear gets rebuilt in class).
    'ssh' => { 'secure' => false }
  },
  'output' => {
    'default' => 'git',
    'git' => {
      'user' => setting('OX_GIT_NAME'),
      'email' => setting('OX_GIT_EMAIL'),
      'single_repo' => true,
      'repo' => File.join(home, 'configs.git')
    }
  },
  'source' => {
    'default' => 'csv',
    'csv' => {
      'file' => File.join(home, 'router.db'),
      'delimiter' => /,/,
      'map' => { 'name' => 0, 'ip' => 1, 'model' => 2, 'group' => 3 },
      # Optional 5th column: an SSH port other than 22.
      'vars_map' => { 'ssh_port' => 4 }
    }
  },
  'model_map' => { 'cisco' => 'ios' },
  'extensions' => {
    'oxidized-web' => {
      'load' => true,
      # Only this machine. nginx in front of it asks for the login.
      'listen' => '127.0.0.1',
      'port' => setting('OX_WEB_PORT').to_i,
      # Never show the enable secret on the web page's node view.
      'hide_node_vars' => %w[enable password]
    }
  },
  'crash' => { 'directory' => File.join(home, 'crashes'), 'hostnames' => false },
  'stats' => { 'history_size' => 10 },
  'pid' => File.join(home, 'pid')
}
# No enable secret = the login lands at "#" already. An empty one would still make Oxidized
# type "enable", so leave it out.
config['vars']['enable'] = enable unless enable.empty?

# OX_REPORT_ONLY=1: only say which logins exist (install.sh --check). Change nothing.
if ENV['OX_REPORT_ONLY'] == '1'
  puts(password.empty? ? 'login: none' : 'login: every device')
  groups.each_key { |name| puts "login: group #{name}" }
  exit 0
end

text = "# Made by the Dire Wolf oxidized install.sh. Edit oxidized.conf and re-run instead.\n" +
       config.to_yaml
tmp = path + '.new'
File.open(tmp, 'w', 0o600) { |f| f.write(text) }
File.rename(tmp, path)
# Tell install.sh which logins exist (names only, never the passwords).
puts(password.empty? ? 'login: none' : 'login: every device')
groups.each_key { |name| puts "login: group #{name}" }

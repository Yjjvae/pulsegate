# Executed once only in the fresh disposable Redmine container. No raw exception text.
require 'json'
require 'securerandom'

module A31SeedDiagnostic
  PHASES = %w[entry runtime_identity rails_key_contract fresh_db default_data input settings_write_readback manager_workflow viewer_role project writer_user writer_membership writer_verify viewer_user viewer_membership viewer_verify seed_issue visibility_metadata complete].freeze
  CODES = %w[RUNTIME_VERSION_MISMATCH SECRET_KEY_CONTRACT FRESH_DB_REQUIRED DEFAULT_DATA_PARTIAL INPUT_SHAPE INPUT_MARKER INPUT_AUTHORITY SETTINGS_READBACK MANAGER_PRIVILEGES WORKFLOW_ENDPOINTS WORKFLOW_TRANSITION USER_IDENTITY PROJECT_VISIBILITY].freeze
  CLASSES = %w[ActiveRecord::RecordInvalid ActiveRecord::RecordNotFound ActiveRecord::RecordNotUnique ActiveRecord::StatementInvalid ActiveRecord::ConnectionNotEstablished ActiveRecord::UnknownAttributeError ArgumentError NameError NoMethodError TypeError JSON::ParserError RuntimeError KeyError].freeze

  class Gate < StandardError
    attr_reader :code

    def initialize(code)
      @code = code
      super('controlled seed gate failure')
    end
  end

  def self.gate(condition, code)
    raise Gate.new(code) unless condition && CODES.include?(code)
  end

  def self.emit(phase, event, error_class = nil, error_code = nil)
    item = {phase: phase, event: event}
    if event == 'error'
      item[:error_class] = error_class
      item[:error_code] = error_code
    end
    STDOUT.puts "A31_SEED_DIAG #{JSON.generate(item)}"
    STDOUT.flush
  end

  def self.stage(phase)
    raise ArgumentError unless PHASES.include?(phase)
    emit(phase, 'entry')
    value = yield
    emit(phase, 'success')
    value
  rescue Gate => error
    code = CODES.include?(error.code) ? error.code : 'STAGE_EXCEPTION'
    emit(phase, 'error', 'SeedGate', code)
    exit 1
  rescue StandardError => error
    klass = CLASSES.include?(error.class.name) ? error.class.name : 'OtherError'
    emit(phase, 'error', klass, 'STAGE_EXCEPTION')
    exit 1
  end
end

STDOUT.sync = true
A31SeedDiagnostic.stage('entry') { true }
A31SeedDiagnostic.stage('runtime_identity') do
  numeric = [Redmine::VERSION::MAJOR, Redmine::VERSION::MINOR, Redmine::VERSION::TINY].join('.')
  A31SeedDiagnostic.gate(numeric == '6.1.7' && Rails.env.production?, 'RUNTIME_VERSION_MISMATCH')
end
A31SeedDiagnostic.stage('rails_key_contract') do
  key = ENV.fetch('SECRET_KEY_BASE', '')
  proof = {
    present: !key.empty?,
    length_hex_128: /\A[0-9a-f]{128}\z/.match?(key),
    effective_matches: Rails.application.secret_key_base == key,
    alias_absent: ENV.fetch('REDMINE_SECRET_KEY_BASE', '').empty?
  }
  # Only booleans, never the key, its hash, env dump, exception message or SQL.
  STDOUT.puts "A31_KEY_PROOF #{JSON.generate(proof)}"
  A31SeedDiagnostic.gate(proof.values.all?, 'SECRET_KEY_CONTRACT')
end
A31SeedDiagnostic.stage('fresh_db') do
  A31SeedDiagnostic.gate(Project.count.zero? && Issue.count.zero?, 'FRESH_DB_REQUIRED')
end
A31SeedDiagnostic.stage('default_data') do
  if Tracker.count.zero?
    A31SeedDiagnostic.gate(Redmine::DefaultData::Loader.no_data?, 'DEFAULT_DATA_PARTIAL')
    Redmine::DefaultData::Loader.load('en')
  end
end
input = A31SeedDiagnostic.stage('input') do
  data = JSON.parse(STDIN.read)
  A31SeedDiagnostic.gate(data.is_a?(Hash) && data.keys.sort == %w[authority marker viewer_password writer_password] &&
    data.fetch('writer_password').is_a?(String) && data.fetch('viewer_password').is_a?(String) &&
    !data.fetch('writer_password').empty? && !data.fetch('viewer_password').empty?, 'INPUT_SHAPE')
  A31SeedDiagnostic.gate(/\Aa31-[a-f0-9]{16}\z/.match?(data.fetch('marker')), 'INPUT_MARKER')
  A31SeedDiagnostic.gate(data.fetch('authority') == "#{data.fetch('marker')}.test:3000", 'INPUT_AUTHORITY')
  data
end
marker = input.fetch('marker')
A31SeedDiagnostic.stage('settings_write_readback') do
  expected = {'host_name' => input.fetch('authority'), 'protocol' => 'http', 'login_required' => '1', 'rest_api_enabled' => '1'}
  Setting.host_name = expected.fetch('host_name')
  Setting.protocol = expected.fetch('protocol')
  Setting.login_required = expected.fetch('login_required')
  Setting.rest_api_enabled = expected.fetch('rest_api_enabled')
  A31SeedDiagnostic.gate(expected.all? { |name, value| Setting.find_by!(name: name).value.to_s == value && Setting.public_send(name).to_s == value }, 'SETTINGS_READBACK')
end
manager, tracker, open_status, closed_status = A31SeedDiagnostic.stage('manager_workflow') do
  manager = Role.find_by!(name: 'Manager')
  A31SeedDiagnostic.gate([:view_issues, :add_issues, :edit_issues].all? { |permission| manager.permissions.include?(permission) }, 'MANAGER_PRIVILEGES')
  tracker = Tracker.find_by!(name: 'Bug')
  open_status = tracker.default_status
  closed_status = IssueStatus.find_by!(name: 'Closed', is_closed: true)
  A31SeedDiagnostic.gate(!open_status.nil? && !open_status.is_closed?, 'WORKFLOW_ENDPOINTS')
  A31SeedDiagnostic.gate(WorkflowTransition.where(role_id: manager.id, tracker_id: tracker.id, old_status_id: open_status.id, new_status_id: closed_status.id).exists?, 'WORKFLOW_TRANSITION')
  [manager, tracker, open_status, closed_status]
end
viewer_role = A31SeedDiagnostic.stage('viewer_role') do
  Role.create!(name: "A31 viewer #{marker}", permissions: [:view_issues])
end
project = A31SeedDiagnostic.stage('project') do
  p = Project.new(name: "PulseGate #{marker}", identifier: marker, is_public: false)
  p.trackers = [tracker]
  p.enabled_module_names = ['issue_tracking']
  p.save!
  p
end
make_user = lambda do |suffix, role|
  user = A31SeedDiagnostic.stage("#{suffix}_user") do
    login = "#{marker}-#{suffix}"
    u = User.new(login: login, firstname: 'A31', lastname: suffix, mail: "#{login}@example.invalid", status: User::STATUS_ACTIVE, language: 'en', admin: false)
    u.password = input.fetch("#{suffix}_password")
    u.password_confirmation = u.password
    u.save!
    u
  end
  A31SeedDiagnostic.stage("#{suffix}_membership") do
    Member.create!(project: project, user: user, roles: [role])
  end
  A31SeedDiagnostic.stage("#{suffix}_verify") do
    A31SeedDiagnostic.gate(user.active? && !user.admin? && user.roles_for_project(project).include?(role), 'USER_IDENTITY')
  end
  user
end
writer = make_user.call('writer', manager)
viewer = make_user.call('viewer', viewer_role)
issue = A31SeedDiagnostic.stage('seed_issue') do
  User.current = writer
  i = project.issues.new(tracker: tracker, author: writer, status: open_status, priority: IssuePriority.default, subject: "#{marker}-seed 中文工单", description: 'A3.1 known persisted fixture 中文')
  i.save!
  i
end
metadata = A31SeedDiagnostic.stage('visibility_metadata') do
  A31SeedDiagnostic.gate(!project.is_public?, 'PROJECT_VISIBILITY')
  {marker: marker, project_id: project.id, project_identifier: project.identifier, writer_id: writer.id, writer_login: writer.login, viewer_id: viewer.id, viewer_login: viewer.login, tracker_id: tracker.id, open_status_id: open_status.id, closed_status_id: closed_status.id, seed_id: issue.id, redmine_version: [Redmine::VERSION::MAJOR, Redmine::VERSION::MINOR, Redmine::VERSION::TINY].join('.'), redmine_full_version: Redmine::VERSION.to_s}
end
A31SeedDiagnostic.stage('complete') do
  STDOUT.puts "A31_SEED #{JSON.generate(metadata)}"
end

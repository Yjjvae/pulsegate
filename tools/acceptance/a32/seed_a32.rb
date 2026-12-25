# A3.2 fresh disposable seed, fixed synthetic fixture only.
require 'json'
module A32
  PHASES = %w[identity key fresh defaults input settings roles accounts projects memberships issues visibility complete].freeze
  def self.check(condition, code)
    raise RuntimeError, code unless condition
  end
  def self.stage(name)
    check(PHASES.include?(name), 'PHASE')
    puts "A32_PHASE #{JSON.generate({phase: name,event: 'entry'})}"
    value=yield
    puts "A32_PHASE #{JSON.generate({phase: name,event: 'success'})}"
    value
  rescue StandardError
    # Deliberately do not emit exceptions/messages/SQL or credential material.
    puts "A32_PHASE #{JSON.generate({phase: name,event: 'error'})}"
    exit 1
  end
end
STDOUT.sync=true
A32.stage('identity') { A32.check(Redmine::VERSION.to_s=='6.1.7.stable' && Rails.env.production?, 'VERSION') }
A32.stage('key') do
  key=ENV.fetch('SECRET_KEY_BASE','')
  checks=[/\A[0-9a-f]{128}\z/.match?(key),Rails.application.secret_key_base==key,ENV.fetch('REDMINE_SECRET_KEY_BASE','').empty?]
  A32.check(checks.all?, 'KEY')
end
A32.stage('fresh') { A32.check([Project,Issue,Member,Attachment,Journal,JournalDetail].all?{|m|m.count.zero?}, 'FRESH') }
A32.stage('defaults') do
  if Tracker.count.zero?
    A32.check(Redmine::DefaultData::Loader.no_data?, 'PARTIAL_DEFAULTS')
    Redmine::DefaultData::Loader.load('en')
  end
end
input=A32.stage('input') do
  d=JSON.parse(STDIN.read(65537)); m=d.fetch('marker')
  A32.check(d.keys.sort==%w[authority marker viewer_password writer_password] && /\Aa32-[a-f0-9]{16}\z/.match?(m) && d['authority']=="#{m}.test:3000", 'INPUT')
  A32.check(%w[writer_password viewer_password].all?{|k|d[k].is_a?(String)&&d[k].ascii_only?&&d[k].length.between?(16,200)} && d['writer_password']!=d['viewer_password'], 'PASSWORD_SHAPE')
  d
end
marker=input['marker']
A32.stage('settings') do
  expected={'host_name'=>input['authority'],'protocol'=>'http','login_required'=>'1','rest_api_enabled'=>'1'}
  expected.each{|k,v|Setting.public_send("#{k}=",v)}
  A32.check(expected.all?{|k,v| Setting.find_by!(name:k).value.to_s==v && Setting.public_send(k).to_s==v},'SETTINGS')
  A32.check(Setting.attachment_max_size.to_i>=32,'ATTACHMENT_LIMIT')
end
manager,viewer_role,tracker,open_status,closed_status=A32.stage('roles') do
  manager=Role.find_by!(name:'Manager')
  A32.check([:view_issues,:add_issues,:edit_issues].all?{|p|manager.permissions.include?(p)},'MANAGER')
  viewer=Role.create!(name:"A32 viewer #{marker}",permissions:[:view_issues],issues_visibility:'all')
  A32.check(viewer.permissions==[:view_issues] && viewer.issues_visibility=='all','VIEWER')
  tracker=Tracker.find_by!(name:'Bug'); op=tracker.default_status
  closed=IssueStatus.find_by!(name:'Closed',is_closed:true)
  A32.check(op && !op.is_closed? && closed.is_closed? && WorkflowTransition.where(role_id:manager.id,tracker_id:tracker.id,old_status_id:op.id,new_status_id:closed.id).exists?,'WORKFLOW')
  [manager,viewer,tracker,op,closed]
end
users=A32.stage('accounts') do
  %w[writer viewer].to_h do |actor|
    login="#{marker}-#{actor}"
    u=User.new(login:login,firstname:'A32',lastname:actor,mail:"#{login}@example.invalid",status:User::STATUS_ACTIVE,language:'en',admin:false)
    u.password=input["#{actor}_password"];u.password_confirmation=u.password;u.save!
    A32.check(u.active? && !u.admin?,'USER')
    [actor,u]
  end
end
project_keys=%w[direct-shared direct-restricted proxy-shared proxy-restricted]
projects=A32.stage('projects') do
  project_keys.to_h do |key|
    p=Project.new(name:"PulseGate A32 #{key}",identifier:"#{marker}-#{key}",is_public:false)
    p.trackers=[tracker];p.enabled_module_names=['issue_tracking'];p.save!
    A32.check(!p.is_public? && p.active? && p.enabled_module_names==['issue_tracking'],'PROJECT')
    [key,p]
  end
end
A32.stage('memberships') do
  projects.each do |key,p|
    Member.create!(project:p,user:users['writer'],roles:[manager])
    Member.create!(project:p,user:users['viewer'],roles:[viewer_role]) if key.end_with?('-shared')
  end
  A32.check(Member.count==6 && MemberRole.count==6,'MEMBERS')
  projects.each do |key,p|
    w=users['writer'];v=users['viewer'];shared=key.end_with?('-shared')
    A32.check(w.roles_for_project(p)==[manager] && [:view_issues,:add_issues,:edit_issues].all?{|perm|w.allowed_to?(perm,p)},'WRITER_ROLE')
    A32.check(v.allowed_to?(:view_issues,p)==shared && !v.allowed_to?(:edit_issues,p)&&!v.allowed_to?(:add_issues,p),'VIEWER_ROLE')
    A32.check(v.roles_for_project(p)==[viewer_role],'VIEWER_MEMBERSHIP') if shared
  end
end
issues=A32.stage('issues') do
  User.current=users['writer']
  out={}
  %w[direct proxy].each do |mode|
    {'open-a'=>'筛选甲','open-b'=>'筛选乙','closed'=>'完成项','hidden'=>'受限项'}.each do |suffix,phrase|
      key="#{mode}-#{suffix}";p=projects["#{mode}-#{suffix=='hidden' ? 'restricted' : 'shared'}"]
      i=p.issues.new(tracker:tracker,author:users['writer'],status:suffix=='closed' ? closed_status : open_status,priority:IssuePriority.default,subject:"#{marker} #{mode} #{phrase}",description:"A3.2 合成工单 #{key} 中文",is_private:false)
      i.save!;out[key]=i
    end
  end
  out
end
A32.stage('visibility') do
  A32.check(issues.size==8 && Issue.count==8 && Attachment.count.zero? && Journal.count.zero? && JournalDetail.count.zero?,'COUNTS')
  issues.each do |key,i|
    A32.check(i.visible?(users['writer']) && i.visible?(users['viewer'])==!key.end_with?('-hidden'),'ISSUE_VISIBILITY')
  end
  A32.check(!Issue.exists?(id:2147483647),'MISSING_ID')
end
A32.stage('complete') do
  puts "A32_SEED #{JSON.generate({marker:marker,writer_id:users['writer'].id,viewer_id:users['viewer'].id,manager_role_id:manager.id,viewer_role_id:viewer_role.id,tracker_id:tracker.id,open_status_id:open_status.id,closed_status_id:closed_status.id,projects:projects.transform_values(&:id),issues:issues.transform_values(&:id),missing_issue_id:2147483647,redmine_version:Redmine::VERSION.to_s})}"
end

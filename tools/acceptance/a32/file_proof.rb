# Fixed, bounded read-only attachment volume verifier. JSON input contains
# only exact SQL disk paths for the disposable synthetic attachment rows.
require 'json'
require 'digest'
require 'find'
begin
  root='/usr/src/redmine/files'
  raise unless File.realpath(root)==root && File.directory?(root) && !File.symlink?(root)
  data=JSON.parse(STDIN.read(65537));raise unless data.is_a?(Array) && data.size<=4
  actual={}; count=0; total=0
  Find.find(root, ignore_error: false) do |path|
    next if path==root
    st=File.lstat(path);raise if st.symlink?
    next if st.directory?
    raise unless st.file? && st.nlink==1
    count+=1;total+=st.size;raise if count>256 || total>8388608
    rel=path.delete_prefix(root+'/');raise unless File.realpath(path)==path
    actual[rel]={bytes:st.size,sha256:Digest::SHA256.file(path).hexdigest}
  end
  refs={}
  data.each do |x|
    raise unless x.keys.sort==%w[id path] && x['id'].is_a?(Integer) && x['id']>0
    rel=x['path'];raise unless rel.is_a?(String) && rel.match?(/\A[A-Za-z0-9_.\/-]{1,512}\z/) && rel.split('/').none?{|p|p.empty? || p=='.' || p=='..'} && !rel.start_with?('/')
    raise unless actual.key?(rel) && !refs.key?(x['id'].to_s)
    refs[x['id'].to_s]={path_sha256:Digest::SHA256.hexdigest(rel),**actual[rel]}
  end
  raise unless refs.values.map{|v|v[:path_sha256]}.uniq.size==refs.size
  projection=actual.to_h{|rel,v|[Digest::SHA256.hexdigest(rel),v]}
  puts JSON.generate({files:projection,refs:refs})
rescue StandardError
  puts '{"gate":"attachment_volume_verification_failed"}'
  exit 1
end

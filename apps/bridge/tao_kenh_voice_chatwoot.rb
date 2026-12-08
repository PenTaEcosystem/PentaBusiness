# Tạo inbox Channel::Api "Web Voice" (đổi tên bằng INBOX_NAME) trong Chatwoot (không gắn AgentBot webhook để tránh lặp).
# Chạy:
#   docker cp tao_kenh_voice_chatwoot.rb chatwoot-rails-1:/tmp/
#   docker exec -e ACCOUNT_ID=3 chatwoot-rails-1 bundle exec rails runner /tmp/tao_kenh_voice_chatwoot.rb
account = Account.find(ENV.fetch('ACCOUNT_ID', '3'))
inbox_name = ENV.fetch('INBOX_NAME', 'Web Voice')
inbox = account.inboxes.find_by(name: inbox_name, channel_type: 'Channel::Api')

unless inbox
  channel = Channel::Api.create!(account: account, webhook_url: '')
  inbox = account.inboxes.create!(name: inbox_name, channel: channel)
end

account.users.find_each do |user|
  InboxMember.find_or_create_by!(inbox: inbox, user: user)
end

puts "VOICE_INBOX_ID=#{inbox.id}"
puts "CHATWOOT_VOICE_INBOX_IDENTIFIER=#{inbox.channel.identifier}"

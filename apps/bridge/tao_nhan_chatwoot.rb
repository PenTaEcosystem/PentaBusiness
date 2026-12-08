# Tạo bộ nhãn CRM trong Chatwoot. Chạy lại nhiều lần được.
#   docker cp tao_nhan_chatwoot.rb chatwoot-rails-1:/tmp/
#   docker cp ../../companies/<cty>/nhan_san_pham.txt chatwoot-rails-1:/tmp/   (nhãn sản phẩm, không bắt buộc)
#   docker exec -e ACCOUNT_ID=3 chatwoot-rails-1 bundle exec rails runner /tmp/tao_nhan_chatwoot.rb
account = Account.find(ENV.fetch('ACCOUNT_ID', '3'))
labels = {
  'y-dinh-bao-gia' => ['#1F7A2E', 'AI: hỏi giá, báo giá, đặt hàng', true],
  'y-dinh-ky-thuat' => ['#1565C0', 'AI: hỏi kỹ thuật, liều lượng, tiêu chuẩn, tài liệu', true],
  'y-dinh-san-pham' => ['#00838F', 'AI: hỏi sản phẩm phù hợp', true],
  'y-dinh-khieu-nai' => ['#C62828', 'AI: khiếu nại, báo sự cố', true],
  'y-dinh-spam' => ['#757575', 'AI: quảng cáo, tin vô nghĩa, đùa', false],
  'y-dinh-chua-ro' => ['#9E9E9E', 'AI: chưa đủ chắc chắn, nhân viên xem lại', false],
  'khach-nong' => ['#E65100', 'AI: sẵn sàng mua', true],
  'khach-am' => ['#F9A825', 'AI: đang cân nhắc cho dự án thật', true],
  'khach-lanh' => ['#90A4AE', 'AI: đang tìm hiểu', false]
}
# Nhãn sản phẩm của công ty: mỗi dòng "<nhãn>|<tên hiển thị>|<mẫu nhận diện>"
products = ENV.fetch('PRODUCT_LABELS_FILE', '/tmp/nhan_san_pham.txt')
if File.file?(products)
  File.readlines(products, encoding: 'bom|utf-8').each do |line|
    line = line.strip
    next if line.empty? || line.start_with?('#')
    key, name, _pattern = line.split('|', 3).map(&:strip)
    labels[key] = ['#6A1B9A', "Nhắc tới #{name}", false] if key&.match?(/\Asp-[a-z0-9-]+\z/) && name
  end
end
labels.each do |title, (color, description, sidebar)|
  label = account.labels.find_or_initialize_by(title: title)
  label.update!(color: color, description: description, show_on_sidebar: sidebar)
end
puts "tai khoan #{account.name}: #{account.labels.count} nhan"

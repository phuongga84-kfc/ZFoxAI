# ZFoxAI

Gửi ảnh JPG, PNG hoặc WebP tối đa 10 MB để Gemini đọc. Chat riêng nhận ảnh có hoặc không có chú thích. Trong nhóm, đặt tag bot ở đầu chú thích của ảnh, ví dụ `@Tên bot giải bài trong ảnh`. Bot lưu phần trả lời dạng chữ trong lịch sử, nên có thể hỏi tiếp về kết quả.

Bot nhận tin nhắn riêng và trả lời khi được tag ở đầu tin nhắn nhóm. Ví dụ, gửi `@Tên bot ai chưa đóng quỹ?` trong nhóm, hoặc gửi `ai chưa đóng quỹ?` khi nhắn riêng. Mọi người trong nhóm đều có thể đọc kết quả người có quyền vừa yêu cầu.

## Cấu hình

Cài thư viện bằng `python -m pip install -r requirements.txt`. Điền các biến vào `.env` của ZFoxAI rồi chạy `python main.py`.

| Biến | Giá trị |
| --- | --- |
| ZALO_BOT_TOKEN, GEMINI_API_KEY, GEMINI_MODEL | Thông tin kết nối Zalo và Gemini đang sử dụng |
| ZALO_BOT_MENTION_NAME | Tên hiển thị khi tag, nếu khác tên SDK cung cấp |
| MONGODB_URI | URI MongoDB dùng cho FoxLabs |
| MONGODB_DATABASE | Tên database, mặc định `foxlabs` |
| ZALO_ADMIN_IDS | Các ID quản trị viên Zalo, phân cách bằng dấu phẩy |

MongoDB cần hỗ trợ transaction (replica set hoặc sharded cluster) để xác nhận thao tác quỹ. Tài khoản MongoDB cần đọc dữ liệu lớp và quỹ, cập nhật `fund_payments`, ghi `fund_transactions` và đọc/ghi các collection `zalo_grants`, `zalo_selections`, `zalo_drafts`. Dùng các index của FoxLabs, gồm index unique sparse trên `fund_transactions.sourcePaymentId`. Khi chưa cấu hình MongoDB, vẫn có thể chat thường và lấy ID.

## Cấp quyền và sử dụng

1. Người dùng nhắn riêng `/id` cho bot rồi gửi ID đó cho quản trị viên. Quản trị viên đầu tiên cũng lấy ID bằng cách này, thêm vào `ZALO_ADMIN_IDS` rồi khởi động lại bot.
2. Trong chat riêng, quản trị viên dùng `/capquyen <ID Zalo> <ID lớp MongoDB> xem` hoặc `ghi`. Kiểm tra bằng `/quyen <ID Zalo>`, thu hồi bằng `/thuhoiquyen <ID Zalo> <ID lớp>`. Muốn dùng dữ liệu lớp, quản trị viên cũng cần được cấp quyền.
3. Gửi `/lop` để xem các lớp được cấp, `/lop <tên hoặc ID>` để chọn cho cuộc trò chuyện hiện tại. Có thể nêu tên lớp trong câu hỏi. Trong nhóm, thêm tag bot trước cả câu hỏi và lệnh.
4. Hỏi bằng tiếng Việt, ví dụ “Cho xem họ tên và mã sinh viên lớp CNTT K4B”, “Số dư quỹ lớp?”, “Mua hoa 200k từ quỹ lớp” hoặc “Đánh dấu đã đóng đợt 1 cho SV001”. Nếu bot hỏi lại quỹ, đợt hoặc mã sinh viên, gửi lại yêu cầu đầy đủ kèm thông tin đó.
5. Kiểm tra bản xem trước rồi gửi `/xacnhan <mã>` hoặc `/huy <mã>` trong vòng 5 phút từ đúng cuộc trò chuyện. Lệnh `/clear` xóa lịch sử chat thường của người gửi trong cuộc trò chuyện hiện tại.

## Kiểm thử

Đặt `MONGOD_TEST_BIN` trỏ tới file thực thi mongod rồi chạy `python -m unittest discover -s tests -v`. Bộ kiểm thử tạo replica set tạm trên localhost và dùng dữ liệu giả.


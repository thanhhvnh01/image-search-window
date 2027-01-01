# Image Search

Tìm file trên máy Windows theo **nội dung bên trong**: chữ trong ảnh, PDF (kể cả PDF scan), Word, Excel, CSV.
Chạy offline hoàn toàn, không gửi dữ liệu đi đâu.

## Cài đặt

Cần Windows 10/11 64-bit và khoảng 300 MB trống. Không cần cài Python hay phần mềm nào khác.

1. Vào trang [Releases](https://github.com/thanhhvnh01/image-search-window/releases), tải `ImageSearch.zip`.
2. Chuột phải vào file, chọn **Extract All…** để giải nén. Đừng chạy app ngay bên trong file `.zip`.
3. Mở thư mục `ImageSearch`, chạy `ImageSearch.exe`. Giữ nguyên thư mục `_internal` nằm cạnh nó.

App chưa ký số nên Windows có thể hiện **Windows protected your PC**. Nếu bạn tải từ đúng trang Releases ở trên,
bấm **More info**, rồi **Run anyway**.

- **Cập nhật:** đóng app, xóa thư mục cũ, giải nén bản mới. Index được giữ lại.
- **Gỡ cài đặt:** xóa thư mục app và thư mục `%LOCALAPPDATA%\ImageSearch` (nơi chứa index).

## Dùng

1. Chọn loại file và nơi quét (một thư mục, nhiều thư mục cách nhau bằng `;`, hoặc **Toàn máy**), bấm **Quét**.
2. Gõ từ cần tìm, nhấn Enter. Có thể tìm ngay trong lúc đang quét.
3. Nhấp đúp vào kết quả để mở file.

Lần quét đầu lâu vì phải đọc chữ trong từng ảnh. Các lần sau chỉ đọc file mới hoặc đã sửa;
ảnh đổi tên hay chuyển thư mục không phải đọc lại.
Bấm **Dừng** lúc nào cũng được, lần sau bấm **Quét** sẽ làm tiếp. Index không tự cập nhật: bấm **Quét** để thêm file mới.

- **Mặc định:** không phân biệt hoa thường và dấu (`hoa don` ra `Hóa Đơn`), khớp cả giữa từ.
- **Tìm trong:** tick **Tên file**, **Nội dung trong file**, hoặc cả hai.
- **Khớp chính xác:** đúng dấu, nguyên từ. Chữ OCR sai dấu sẽ bị sót ở chế độ này.
- **GPU hay CPU:** app tự đo và chọn cái nhanh hơn trên máy bạn, hiện ở dòng trạng thái khi quét.
- **Máy yếu:** ở hàng **Chỉ quét**, bỏ tick **Ảnh** để quét tài liệu trước, quét ảnh sau khi rảnh máy.
- **Quyền admin:** chỉ để liệt kê nhanh file khi quét cả ổ NTFS. Từ chối thì app duyệt thư mục bình thường.

## Giới hạn

- Không đọc chữ viết tay, ảnh chèn trong Word/Excel, file có mật khẩu, định dạng cũ `.doc`/`.xls`, ảnh `.heic`.
- Bỏ qua `Windows`, `Program Files`, `ProgramData`, `AppData`, `node_modules`, `.git` và file OneDrive chưa tải về máy.
- Index chứa **toàn bộ chữ** đọc được từ file của bạn, không mã hóa, nằm ở `%LOCALAPPDATA%\ImageSearch`.
  Nút **Xóa index** xóa sạch.

## Build từ mã nguồn

Cần Python 3.12 64-bit và Git.

```powershell
git clone https://github.com/thanhhvnh01/image-search-window.git
cd image-search-window
powershell -ExecutionPolicy Bypass -File build.ps1   # tạo dist\ImageSearch.zip
.venv\Scripts\python -m unittest                     # chạy test
```

## Giấy phép

Mã nguồn theo [MIT](LICENSE). Thư viện và model đi kèm có giấy phép riêng, xem [LICENSE-THIRD-PARTY.md](LICENSE-THIRD-PARTY.md).

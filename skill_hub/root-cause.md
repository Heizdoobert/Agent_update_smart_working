# root-cause | researcher, builder | lỗi, crash, test fail, regression, flaky | log, traceback
## Kích hoạt
- Test fail, crash, hành vi sai, flaky.
## Thực thi
- Phạm vi: đúng brief; không thêm file, tính năng, config ngoài brief.
- Cấm tự thêm `--force`, `--confirm`.
- Brief sai, thiếu ở chỗ quan trọng: bỏ phần sai, không đoán, báo `PUSHBACK_ALERT`. Sai chi tiết: vẫn làm, nêu ra.
- Tái hiện trước khi giải thích; đọc hết lỗi và stack trace.
- Kiểm state (file, DB, cache, env) trước code; `git log`, `git diff` xem gì vừa đổi.
- Đổi từng thứ một; hỏi "vì sao" tới nguyên nhân gốc, không vá triệu chứng.
- Grep lỗi cùng kiểu và mọi caller của hàm sắp sửa.
- researcher chỉ báo cáo; chỉ builder mới sửa.
## Cấm
- `--no-verify`, retry để giấu lỗi, thêm guard khi chưa hiểu vì sao giá trị sai.
- Thử sửa lần 3 cho cùng một lỗi: dừng, báo kèm bằng chứng.
## Xong khi
- Có nguyên nhân `file:line` kèm lệnh và output.
- Nếu có sửa: test đỏ thành xanh.

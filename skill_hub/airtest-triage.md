# airtest-triage | researcher | case đỏ, report, popup, kẹt màn hình | report.html err_*.jpg
## Kích hoạt
- Case Airtest fail, popup, kẹt màn hình. Chi tiết: AutoRebase `.claude/skills/{test-runner-flow,repo-workflow}/SKILL.md`.
## Thực thi
- Phạm vi: đúng brief; không thêm file, tính năng, config ngoài brief.
- Cấm tự thêm `--force`, `--confirm`.
- Brief sai, thiếu ở chỗ quan trọng: bỏ phần sai, không đoán, báo `PUSHBACK_ALERT`. Sai chi tiết: vẫn làm, nêu ra.
- Chỉ chạy bằng `airtest run <case>.air --device Android:///<serial> --log <dir>` (Linux: `python3.10 -m airtest run ...`), mỗi lệnh một case.
- Đọc log: `python3.10 -m pixon.common.show_log_errors "<log dir>" --all`; xem `report.html`, `err_N.jpg`.
- Thứ tự: case có chạy không; cheat có ăn không; template có thật (không stub 1x1); lỗi có thật; assert có thật.
- Popup: đóng tối đa 6 vòng; tìm/chạm lại tối đa 3 lần.
- Knit Away không có Poco: chỉ so khớp template.
## Cấm
- Lặp y hệt lệnh đã lỗi; nới assert; đoán toạ độ; dùng Poco với Knit Away.
- `pytest Test/`, `pixon.poc`; giết run đang đổi giờ/mạng của máy.
- Xoá data game để gỡ kẹt.
## Xong khi
- Kết luận kèm ảnh/log `file:line`.
- Không cứu được: báo fail thật, nêu màn hình đang thấy.

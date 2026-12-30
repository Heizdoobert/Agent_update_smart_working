# tracking-check | researcher, ops | tracking, event, logcat, RCM dictionary | *-tracking/ dictionary.json
## Kích hoạt
- Kiểm event analytics game theo RCM Event Dictionary (repo automationFactory). Chi tiết: `.claude/skills/{tracking-core,<game>-tracking}/SKILL.md`.
## Thực thi
- Phạm vi: đúng brief; không thêm file, tính năng, config ngoài brief.
- Cấm tự thêm `--force`, `--confirm`.
- Brief sai, thiếu ở chỗ quan trọng: bỏ phần sai, không đoán, báo `PUSHBACK_ALERT`. Sai chi tiết: vẫn làm, nêu ra.
- Bắt log: `adb -s <serial> shell setprop log.tag.FA-SVC VERBOSE`, rồi `adb -s <serial> logcat -v epoch FA-SVC:V '*:S' > <log>`.
- Chơi theo `<game>-tracking/routes.md`, đọc phần safety của game trước.
- Chấm: `python3 .claude/skills/tracking-core/check.py --game <game>-tracking --report <report.md> <log>`.
- Chỉ chơi lại event `NOT_SEEN`. Cả lượt tự động: `./tracking` ở gốc repo.
## Cấm
- Agent tự phán PASS/FAIL; sửa tay report.
- Chạm giá tiền thật, quảng cáo thật; reset, xoá data, gỡ cài đặt game.
## Xong khi
- Có `report.md` và exit code (0 PASS, 1 FAIL, 2 còn OPEN/chưa bắn).

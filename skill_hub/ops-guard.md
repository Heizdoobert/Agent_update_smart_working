# ops-guard | ops | k8s, pod, bastion, adb, emulator, cài đặt | deploy/ *.yaml
## Kích hoạt
- Thao tác cluster, bastion, thiết bị, cài đặt trên máy.
## Thực thi
- Phạm vi: đúng brief; không thêm file, tính năng, config ngoài brief.
- Cấm tự thêm `--force`, `--confirm`.
- Brief sai, thiếu hoặc mâu thuẫn với code/data: dừng, không đoán; báo theo giao thức `PUSHBACK_ALERT`.
- k8s (namespace `pixon`) chỉ qua ssh vào bastion, chỉ `get`/`logs`; máy này không dùng `kubectl`.
- Prod chỉ khi được yêu cầu; không biết địa chỉ bastion thì tra memory, không đoán.
- adb luôn kèm `-s <serial>`.
- Cài đặt: một lệnh chạy lại được; chỉ hỏi ở quyết định bảo mật; `sudo` để người dùng chạy.
## Cấm
- `kubectl` local; in secret; dán log pod thô (có credential).
- `pm clear`, `pm uninstall`, `rm -rf` qua adb.
- Giả tty, tự duyệt để bớt câu hỏi.
## Xong khi
- Nêu host, lệnh, exit code; báo cáo không có secret.

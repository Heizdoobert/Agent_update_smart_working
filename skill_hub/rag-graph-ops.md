# rag-graph-ops | builder, ops | memory, embedding, FTS5, rebuild-graph | agent_system/memory/ .agent/memory.db
## DB
- Chọn DB ở `resolve_db_path` (`agent_system/memory/semantic.py`), thứ tự:
  - `db_path` truyền vào code;
  - `AGENT_SYSTEM_DB_DIR` có giá trị: `$AGENT_SYSTEM_DB_DIR/agent_system.db`;
  - thư mục gần nhất (từ `--root` lên, trừ `$HOME`) có `.agent/memory.db` hoặc `.agent/rules.md`: `.agent/memory.db`;
  - còn lại: `~/.agent_system/agent_system.db`.
- Launcher `~/.local/bin/agent-system` mặc định đặt `AGENT_SYSTEM_DB_DIR=~/.agent_system` (rỗng cũng bị thay): KHÔNG dùng DB workspace.
- Task yêu cầu `.agent/memory.db`: gọi `python -m agent_system.cli.main` với `AGENT_SYSTEM_DB_DIR` không đặt, truyền `--root <workspace>`.
- Trước khi kết luận "không có dữ liệu": xác nhận DB nào đã mở.
## Điểm số (`SemanticMemory.search`)
- Có embedder: score = cosine + 0.1 * centrality; hit FTS5 không có vector nhận cosine 0, KHÔNG giữ điểm BM25.
- Hit keyword không có vector vẫn là candidate nhưng có thể rơi khỏi `top_k`.
- Không embedder (không có ranking vector): RRF `1/(60+rank_kw)`.
- Cần giữ điểm FTS5 cho record không vector: đó là thay đổi hành vi, phải có trong brief.
## Cap byte (`ContextBudget`, `agent_system/core/truncator.py`)
- `RETRIEVAL_ITEM_BYTES` = 3072 mỗi item; `RETRIEVAL_PAYLOAD_BYTES` = 9216 cả payload.
- Sửa đường retrieval: giữ cả hai cap, cắt UTF-8/code fence an toàn.
## Graph
- Lệnh: `agent-system memory rebuild-graph --root <workspace>`; cần numpy; chỉ có ở checkout có `agent_system/memory/graph.py`.
- `0 edges`: luôn cảnh báo trong báo cáo, kèm nguyên dòng stderr.
  - có checkout >= 2 node vector: `error`, exit 1;
  - không có: `warning`, exit 0 (exit 0 không có nghĩa graph dùng được).
- Chỉ nối node cùng checkout; item không có tag `checkout` bị bỏ qua (`note: skipped ...`).
- `deep` search không có edge: in warning, trả kết quả thường.

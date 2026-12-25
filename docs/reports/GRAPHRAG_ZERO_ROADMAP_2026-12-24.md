# Audit retrieval hiện tại và roadmap GraphRAG Zero (hybrid)

- Ngày: 2026-12-24. HEAD: `3d89c34`. Chỉ audit và roadmap; không sửa source code.
- Giả định: "legacy RAG" = retrieval của chính repo này **[VERIFY]** (người dùng chưa xác nhận).
- Gốc đường dẫn: mọi `file:line` tính từ [agent_system/](file:///mnt/second_drive/Agent_system/agent_system/), trừ khi ghi khác.
- Định hướng: hybrid. Legacy giữ vai trò Fast Path; GraphRAG Zero là lớp thêm, không rebuild.

## Header

### Retrieval paths

| Id | Path | Vị trí | Embeddings |
|---|---|---|---|
| P1 | Hybrid memory search: FTS5/BM25 + cosine brute-force, fused bằng RRF | `memory/semantic.py:383-444`; caller: `mcp/handlers/memory.py:26`, `mcp/handlers/context.py:150`, `cli/commands/memory.py:64`, `reasoning/priors.py:155` | Có |
| P2 | Parent expansion (chỉ top 3) | `memory/semantic.py:446-532` | Theo P1 |
| P3 | Skill matching (keyword + vector) | `skills/registry.py:299-328`, gọi từ `mcp/handlers/context.py:112-136` | Có (trong memory) |
| P4 | Approved store: đếm token trùng | `memory/approved.py:35-50` | Không |
| P5 | Recipe lookup theo exact key | `mcp/handlers/memory.py:60-66` | Không |
| P6 | grephook: ngữ cảnh symbol khi grep (tra cứu cấu trúc, không phải memory) | `grephook/` | Không |

GraphRAG Zero chỉ áp vào **P1** (kèm P2). Dựng đồ thị từ hình học embedding cần vector lưu bền, và chỉ P1 có.

### Mức sẵn sàng của 4 khối đầu vào

| Khối | Trạng thái | Ghi chú |
|---|---|---|
| Tech stack | Có | Python >=3.14 (`../pyproject.toml:5`), SQLite WAL + FTS5, không có vector DB (bảng BLOB `memory_vectors`, `storage/sqlite_store.py:142`), `snowflake-arctic-embed-xs` 384 chiều (`memory/embedder.py:9`), `fastembed` tuỳ chọn (`../pyproject.toml:9`): có trong `.venv`, không có trong `python3.14` hệ thống |
| Indexing code | Có | `memory/semantic.py:212-379`, `sdk/ingestion.py:265-398`, `storage/sqlite_store.py:95-196` |
| Retrieval code | Có | P1-P6, `core/truncator.py`, `mcp/tools.py:411-432` |
| Data + failing queries | **Thiếu** | Không có failing query hay bộ query kèm kết quả kỳ vọng nào được cung cấp. Không tự bịa. Các case tái hiện dưới đây đều là synthetic |

### Nguồn và độ tin cậy

| Nguồn | Độ tin cậy |
|---|---|
| Đọc code tại `3d89c34` | Cao |
| Tái hiện synthetic trên scratch DB (chạy lại khi viết báo cáo, dùng `.venv`): store split, dedup stale, edit stale, cosine lệch chiều, delete path, chuỗi 2 tài liệu, phân bố chunk, payload large parent, search lặp, dedup merge làm re-ingest lỗi | Cao về cơ chế; không chứng minh tần suất ngoài thực tế |
| Pseudo-code Phần 4 nối vào bản `git archive 3d89c34` trong thư mục tạm | Chỉ trong các kịch bản ở mục "Kịch bản đã chạy"; chưa từng chạy trong repo thật |
| Số đếm DB thật (từ bản copy) và timing cosine scan | Trung bình: kế thừa từ vòng researcher, không đo lại |
| Thông tin GraphRAG Zero | Thấp, toàn bộ **[VERIFY]** |

Báo cáo cũ `docs/reports/CONTEXT_ROT_AUDIT_2026-12-24.md` viết tại `73a3ca7`, đã lỗi thời một phần; không dùng điểm của nó.

### GraphRAG Zero (tất cả [VERIFY], chủ yếu nguồn thứ cấp)

- Đồ thị dựng từ hình học embedding; không gọi LLM khi index, và (cấu hình real-time) không gọi LLM khi query trước lúc trả lời **[VERIFY]**.
- Benchmark của Microsoft ở 50 chunk: assertion coverage 53.4% (vector) so với 57.4% (GraphRAG Zero); vector vẫn giữ chunk precision cao hơn **[VERIFY]**. Đây không phải lợi ích đã chứng minh cho repo này.
- Được cung cấp trong Foundry IQ **[VERIFY]**. Chưa xác nhận có open source. Vì vậy roadmap này là **tự implement ý tưởng**, không phải dùng library.
- Nguồn: <https://www.microsoft.com/en-us/research/story/the-evolution-of-graphrag-advancing-systems-and-evaluation-together/>, <https://nowucca.com/research/graphrag-zero/>

### Rubric

- **Critical**: đang chủ động gây câu trả lời sai, mất thông tin hoặc context phình không kiểm soát. Bắt buộc có case tái hiện được hoặc mất dữ liệu tất định kèm `file:line`; nếu không thì tối đa Medium.
- **Medium**: chạy được nhưng xuống cấp khi quy mô lớn hoặc query khó.
- **Good**: đã có và hiệu quả.

---

## Phần 1: Audit

| Criterion | Score | Evidence (file:line) | Worst offender | Consequence |
|---|---|---|---|---|
| 1 Chunking & Boundary Loss | **Critical** | `sdk/scanner.py:16`, `sdk/ingestion.py:259`, `:300`, `:378-398` | Chỉ đọc 50,000 byte đầu của mỗi doc | Phần sau không bao giờ tìm được |
| 2 Multi-hop & Cluster Blindness | Medium | `memory/semantic.py:410`, `:479-491`, `:559`, `:615-619` | Không có quan hệ giữa các item; không có relevance floor | Query không liên quan vẫn trả 5 item; nhân quả nhiều bước phụ thuộc may rủi |
| 3 Context Rot & Lost-in-the-Middle | **Critical** | `memory/semantic.py:479-491`, `:672-673`; `core/truncator.py:109-124`; `mcp/tools.py:416-419` | Parent 32 KB lặp lại chiếm hết budget | `agent_memory_search` expand trả 1/7 item |
| 4 Lack of Query Routing & Decomposition | Medium | `memory/semantic.py:410-424` | Một chiến lược cho mọi query | Query khó và query tra cứu được xử lý như nhau |
| 5 Multi-turn RAG Accumulation | Medium | `mcp/tools.py:356-366` | `session_id` chỉ dùng để đếm token | Cùng search gọi lại gửi lại nguyên payload |
| 6 Indexing & Incremental Update | **Critical** | `sdk/ingestion.py:118`, `:370-375`, `mcp/handlers/base.py:49`, `storage/sqlite_store.py:24`, `memory/semantic.py:243-246`, `:267-277`, `:323-329` | `init --auto` ghi vào DB mà MCP search không đọc | Docs đã index nhưng search trả `[]` |

### 1 Chunking & Boundary Loss: Critical

**Cái gì hỏng.** `_read_document` chỉ đọc `MAX_DOC_READ_BYTES = 50_000` (`sdk/scanner.py:16`, `sdk/ingestion.py:259`), và chỉ phần đó được chunk (`:300-301`). Đây là mất dữ liệu tất định. Trong repo, một file `.md` tracked vượt ngưỡng: `tasks/deep-testing/report.md` 106,481 byte, nhưng scanner **không** chọn file này: nó chọn 36 doc, không doc nào vượt 50,000 byte. Vì vậy mất dữ liệu này hiện chưa xảy ra với chính repo; nó xảy ra với mọi doc được chọn mà lớn hơn ngưỡng. Ngoài ra chunker chỉ tách H1/H2 (`:391`), không có size cap, không overlap, không theo dõi code fence (12 dòng `#` trong fence bị coi là heading). Đo trên 65 file `.md`: 511 chunk, p50 1,017 B, p99 14,192 B, max 42,379 B; 168 chunk vượt 512 token. Đếm lại bằng `_chunk_markdown` trên 50,000 byte đầu của 65 file và tokenizer của model: 496 chunk, 158 vượt (riêng 36 doc scanner chọn: 231 chunk, 75 vượt). `fastembed` **có** cắt ở 512 token (tokenizer lúc chạy có `truncation.max_length = 512`).

**Vì sao quan trọng.** Chunk lớn cho một vector đại diện kém; vì bị cắt ở 512 token nên phần đuôi không tham gia vector search, và các cạnh đồ thị W1 sẽ chỉ phản ánh phần đầu.

**Người dùng cảm nhận.** "Nội dung có trong tài liệu mà agent bảo không biết."

### 2 Multi-hop & Cluster Blindness: Medium

**Cái gì hỏng.** Mỗi nhánh lấy top 25 (`memory/semantic.py:410`), không có liên kết giữa các item. Parent chỉ đi một bước qua `source_issue_key` / `source_task_id` (`:479-491`). Vector branch không có ngưỡng (`:615-619`), FTS nối từ bằng `OR` (`:559`). Tái hiện: query không liên quan vẫn trả 5 item.

**Chưa chứng minh.** Chuỗi nhân quả 2 tài liệu **không** tái hiện được: tài liệu nguyên nhân (không chung từ nào với query) vẫn về rank 2 (cosine 0.5104 so với 0.4884 của filler kế tiếp, biên rất mỏng). Chỉ một cặp synthetic. Vì vậy không chấm Critical.

**Vì sao quan trọng / cảm nhận.** Với store lớn, biên mỏng như trên dễ bị filler chen mất: agent nêu triệu chứng mà không nêu nguyên nhân (giả thuyết, chưa đo).

### 3 Context Rot & Lost-in-the-Middle: Critical

**Cái gì hỏng.** Top 3 mỗi item gắn tới 32,768 byte parent trace (`core/truncator.py:24`, `memory/semantic.py:486-491`); recipe parent không cap (`:480-482`); các chunk anh em gắn lặp cùng một parent. `_truncate_results` cắt item tràn rồi `break` (`:672-673`); egress JSON giữ đầu, bỏ đuôi (`core/truncator.py:109-124`).

**Tái hiện (parent 40 KB, 8 item, synthetic).**
- MCP `agent_memory_search` `expand_parents=true`: 33,119 / 49,152 byte, **1 trên 7** item.
- MCP search mặc định: 2,038 byte, đủ 7 item.
- `agent_context_prepare`: 49,150 byte, đủ 5 item (`top_k=5`), có sandwich (`mcp/handlers/context.py:159-163`).
- CLI `memory search --expand-parents`: 3,178 byte, 1 item (default `max_bytes=3072`, `memory/semantic.py:388`).

Sandwich chỉ có ở `context_prepare`. `format_for_prompt` (`memory/semantic.py:680-709`) không có production caller. Không có reranker.

**Vì sao quan trọng / cảm nhận.** Một trace dài đẩy mất toàn bộ kết quả còn lại và đốt khoảng 8k token cho một kết quả: agent "quên" các memory khác và phiên nhanh đầy.

### 4 Lack of Query Routing & Decomposition: Medium

**Cái gì hỏng.** Không có classifier hay decomposition; chỉ `top_k` và `expand_parents` thay đổi (`memory/semantic.py:383-424`, `mcp/handlers/memory.py:20-23`). Không có case tái hiện câu trả lời sai, nên tối đa Medium.

**Vì sao quan trọng / cảm nhận.** Câu hỏi "vì sao X dẫn đến Y" chỉ nhận một lần search phẳng; người dùng phải tự hỏi nhiều lượt.

### 5 Multi-turn RAG Accumulation: Medium

**Cái gì hỏng.** `session_id` chỉ được dùng cho token accounting (`mcp/tools.py:356-366`). Tái hiện: cùng search hai lần cho payload giống hệt 33,119 byte (cùng sha256), accounting tăng từ 33,119 lên 66,238.

**Vì sao không Critical.** Mức tăng tuyến tính, có trần mỗi lượt, và message history thuộc host; chưa có phiên thật nào cho thấy search lặp. Server **không thể** xoá message host đã giữ.

**Người dùng cảm nhận.** Phiên dài bị compact sớm hơn.

### 6 Indexing & Incremental Update: Critical

**Cái gì hỏng (đều tái hiện, synthetic).**
1. `init --auto` ghi `<root>/.agent/memory.db` (`sdk/ingestion.py:118`); MCP search đọc store mặc định `agent_system.db` (`mcp/handlers/base.py:49`, `storage/sqlite_store.py:24`). Kết quả: `[]` trong khi DB của repo có 2 hit. Tên file khác nhau, nên chỉ đổi `AGENT_SYSTEM_DB_DIR` không làm hai bên trùng nhau.
2. Dedup merge cập nhật `content` nhưng không cập nhật `semantic_memories.embedding` (`memory/semantic.py:267-277` so với `:323-329`).
3. Sửa item khi tắt embedder: vector cũ còn nguyên trong `memory_vectors` (`:243-246`, `:323`), search chấm điểm nội dung mới bằng vector cũ.
4. Không lưu model/dim; cosine giữa 384 và 768 chiều vẫn trả số (0.707), không báo lỗi: `np.dot` ném `ValueError`, bị nuốt, rơi về `zip` cắt vector (`memory/embedder.py:69-74`).
5. Không có delete path cho item không phải document.
6. Insight có cosine >= 0.90 với một chunk tài liệu bị merge vào dòng chunk đó và ghi đè `source_task_id` (`memory/semantic.py:267-277`). `_clear_document` chọn dòng theo `source_task_id` (`sdk/ingestion.py:370-375`) nên bỏ sót dòng này; re-ingest tài liệu sau khi sửa ném `IntegrityError: UNIQUE constraint failed: semantic_memories.item_id`. Tái hiện trên HEAD chưa sửa: ingest doc, index insight trùng nội dung chunk 0, sửa doc, ingest lại. Tài liệu đó kẹt ở bản cũ.

**Điểm tốt đã có.** Document được cập nhật nguyên khối trong một transaction `immediate` với kiểm tra fingerprint (`sdk/ingestion.py:304-322`, `:368-376`). Đây là asset tốt cho W1.

**Người dùng cảm nhận.** "Đã init mà agent không tìm thấy gì"; "sửa memory rồi mà vẫn khớp theo nội dung cũ".

### Không chấm / không xác minh được

- Chất lượng ranking (precision/recall): không có failing query hay ground truth.
- Tần suất các lỗi trên ngoài thực tế. DB thật (bản copy): home 732 memories, 730 vectors, 506/732 `semantic_memories.embedding` NULL; repo `memory.db` 18; 0 item trùng giữa hai DB (nhất quán với lỗi store split). 10/226 item có hai vector khác nhau, **chưa quy được nguyên nhân**.
- Giới hạn input của model, `AGENT_SYSTEM_DB_DIR` trên host thật.

### Worst offender tổng thể

**Criterion 6, lỗi store split của `init --auto`** (`sdk/ingestion.py:118` so với `mcp/handlers/base.py:49`): mất 100% tài liệu đã index khỏi MCP search, im lặng, trên đúng đường bootstrap được khuyến nghị.

---

## Phần 2: Roadmap ba Window

### Điều kiện tiên quyết (W0)

| Id | Việc | Vị trí | Vì sao chặn |
|---|---|---|---|
| W0.0 | Migration đánh số qua `PRAGMA user_version` theo ADR 0004 (migration 1: baseline gồm `ALTER`, migration 2: copy `memories` sang `semantic_memories`, theo `docs/DATABASE_DESIGN.md` DB-1). Mở DB đã migrate không xin write lock | `storage/sqlite_store.py:95-196` | ADR 0004 đã Accepted; mọi bước schema và data có đúng một số (bảng ở Phần 4), không thêm bằng `IF NOT EXISTS` rời |
| W0.1 | Ingest ghi doc memory vào DB global (đường `memory_only` đã có, id có prefix checkout); `.agent/memory.db` chỉ còn là scan index dựng lại được, đúng ADR 0004 | `sdk/ingestion.py:113-118` | Đồ thị dựng trên DB không ai đọc là vô ích |
| W0.2 | Ghi `memory_vectors` trong `_persist`; UPDATE cả `embedding`; blob None thì xoá vector | `memory/semantic.py:261-329` | Cạnh "cùng transaction" không thể có khi vector ghi ở transaction riêng |
| W0.3 | Migration 3: cột `model` cho `memory_vectors`; so chiều trước khi cosine | `storage/sqlite_store.py:142`, `memory/embedder.py:52-74` | Chống drift |
| W0.4 | Dedupe parent trùng giữa các chunk anh em; cap mỗi item (content + parent) 4,096 B khi expanded, nằm trong `HOOK_CAP_ITEMS` ở W3 | `memory/semantic.py:475-495` | Parent lặp tốn budget. Neighbour không phụ thuộc việc này để lọt cap vì `_fit` không bỏ item (S2) |
| W0.5 | Chunk cap, code-fence state, bỏ cắt im lặng 50,000 byte | `sdk/ingestion.py:255-263`, `:378-398` | Vector/cạnh phải đại diện cả chunk |
| W0.6 | Bộ query có nhãn (người dùng cung cấp) | ngoài code | Không hiệu chỉnh được τ, floor, và không đo được lợi ích |
| W0.7 | Dedup không merge vào chunk tài liệu (`item_id NOT LIKE 'doc:%'`); migration 4 (data) đổi id cho các dòng `doc:%` đã bị insight ghi đè sang `ins-...` và đánh dấu tài liệu để ingest lại | `memory/semantic.py:331-379`, `sdk/ingestion.py:370-375` | Re-ingest lỗi `IntegrityError` thì cạnh của tài liệu đó không bao giờ được dựng lại |

### Ba Window

| Window | Insertion Point | Asset Reused | Artifact Produced | LLM Cost | Criteria Impact | Risk |
|---|---|---|---|---|---|---|
| W1 Indexing Layer (Zero-LLM Graph Construction) | `SemanticMemory.index_document._persist` (`memory/semantic.py:261-311`); `KnowledgeIngester._write_document` / `_clear_document` (`sdk/ingestion.py:330-376`) | `memory_vectors`, `embedder.cosine`, transaction `immediate`, checkout tag | Migration 5: bảng `memory_edges`, 2 trigger (cột `model` đã có từ migration 3); lệnh offline backfill / rebuild | 0 | 2, 6 | Giữ writer lock lâu; cạnh nhiễu |
| W2 Query Router / Dual-Path Layer | Trong `SemanticMemory.search`, sau RRF (`memory/semantic.py:424-433`) | `_normalize_ascii`, `_checkout_clause`, `_row_to_item` | `HOOK_ROUTER`, `_deep_expand` | 0 | 2, 4 | Phân loại sai; tăng latency |
| W3 Post-Retrieval Compression Layer (anti-Context Rot) | `mcp/handlers/memory.py:34`, `mcp/handlers/context.py:157-163` | `_fit` / `_shares` (`mcp/handlers/context.py:57-76`), `StructuralTruncator`, `ContextBudget`, sandwich `context.py:159-163`, bảng `sessions` | `HOOK_CAP_ITEMS`, `HOOK_POST_RETRIEVAL`, delivery ledger | 0 | 3, 5 | Mask nhầm sau khi host compact |

```mermaid
flowchart LR
  subgraph W1["W1 Indexing Layer"]
    I["index_document / _write_document"] --> V[("memory_vectors + model")]
    V --> E[("memory_edges")]
  end
  subgraph W2["W2 Query Router"]
    Q["query"] --> R{"HOOK_ROUTER"}
    R -->|fast| F["FTS5 + cosine + RRF"]
    R -->|deep| D["Fast + 1-hop neighbours"]
  end
  subgraph W3["W3 Post-Retrieval Compression"]
    C["Budget Cap"] --> M["Observation Masking"] --> S["Sandwich + Prompt Assembly"]
  end
  E --> D
  F --> C
  D --> C
```

### W1: cạnh dựng AT INDEX TIME

**Edge table** (mọi số là đề xuất, chưa hiệu chỉnh):

```sql
CREATE TABLE IF NOT EXISTS memory_edges (
  src TEXT NOT NULL, dst TEXT NOT NULL,
  kind TEXT NOT NULL,          -- 'knn' | 'adjacent'
  weight REAL NOT NULL, model TEXT NOT NULL,
  PRIMARY KEY (src, dst, kind)
);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON memory_edges(dst);
```

- **kNN edge:** k = 8, giữ khi cosine >= τ = 0.75; lưu hai chiều. τ phải hiệu chỉnh từ phân bố cosine trên 730 vector thật (chưa đo). Item cosine >= 0.90 thường đã bị dedup merge (`memory/semantic.py:38`), trừ khi khác issue key hoặc ngược polarity.
- **Document-adjacency edge:** chunk `i` và `i+1` cùng document, weight cố định 0.80. Thứ tự chunk đủ để sinh cạnh, nhưng v1 chỉ dựng khi **cả hai chunk có vector**, vì `_deep_expand` JOIN `memory_vectors` và chấm neighbour bằng cosine với query.
- **Cluster method:** không dùng ở v1. "Cluster" = hàng xóm 1-hop. Connected components hoặc community detection dễ tạo cụm không trần.
- **Phạm vi:** chỉ nối item cùng checkout (`IS`, giống `_dedupe_or_none` tại `memory/semantic.py:361`); lọc checkout lần nữa khi đọc.
- **Add:** tính kNN cho item mới ngay trong transaction ghi item.
- **Edit:** trigger `AFTER INSERT ON memory_vectors` (chạy cả với `INSERT OR REPLACE`) xoá cạnh cũ, sau đó dựng lại. Tắt embedder: xoá vector (W0.2), trigger `AFTER DELETE` xoá cạnh.
- **Delete:** trigger trên `memory_vectors` cộng DELETE tường minh trong `_clear_document`. Delete path cho insight phải xoá cả `memories`, nếu không `_ensure_legacy_rows` có thể chép dòng trở lại `semantic_memories` (`memory/semantic.py:150-176`).
- **Rebuild:** trigger xoá **cả cạnh `adjacent`** mỗi khi dòng vector bị ghi lại hoặc xoá. Đường dựng lại: `index_document` và `_write_document` gọi `HOOK_INDEX_GRAPH` trong cùng transaction; mọi đường ghi vector khác (backfill, đổi model, bản cài cũ) phải theo sau bằng `HOOK_REBUILD_GRAPH` cho từng checkout. Hàm này **xoá trước** mọi cạnh của checkout đó (nên nâng τ hoặc hạ k không để lại cạnh cũ) rồi dựng lại trong cùng một transaction `immediate`; checkout khác không bị đụng, lỗi giữa chừng thì rollback về cạnh cũ. Cạnh `adjacent` suy lại từ id `doc:...:i` theo `source`; dòng `brownfield_doc` thiếu `source` hoặc hậu tố `:<int>` (ghi được qua CLI `--category`) chỉ nhận cạnh kNN, được đếm và trả về cho lệnh in ra.
- **Chi phí lock khi rebuild:** giữ writer lock suốt một checkout. Đo ở vòng review (máy đang tải): 9.3 s ở 730 dòng, 85.9 s ở 2,000 dòng. Trong lúc đó writer khác chờ rồi lỗi `database is locked` (ghi có retry: khoảng 27 s; `transaction()` không retry, vd. ingest: 5 s). Vì vậy rebuild là **lệnh offline tường minh** (đề xuất `agent-system memory rebuild-graph`), chạy khi không có agent nào đang ghi; không bao giờ chạy lúc mở DB, search hay index.
- **Model stamp:** `memory_vectors.model`; dòng NULL (kể cả do bản cài cũ ghi) không tham gia đồ thị cho tới khi backfill.
- **Backfill:** nguồn là `memories` LEFT JOIN `memory_vectors`, không dùng `semantic_memories.embedding`. Embed lại dòng thiếu vector (home DB: 2/732) và dòng chưa có stamp (không biết model nào sinh ra), rồi mới dựng cạnh. Thiếu `fastembed` thì abort, không làm nửa vời.
- **Chi phí index:** mỗi item mới một lần quét cosine: 21.5 ms ở 730 dòng, 249 ms ở 10k dòng (synthetic). Ngoại suy backfill kiểu quét từng item: khoảng 16 s ở 730, khoảng 41 phút ở 10k (ngoại suy, chưa đo). Vì vậy nạp vector một lần mỗi transaction, và chạy backfill theo batch nhỏ.
- **Phương án thay thế:** suy ra hàng xóm lúc query (không bảng, không stale), nhưng trả thêm một lần quét mỗi seed. Không chọn vì yêu cầu là dựng cạnh at index time.

**Giới hạn cần nói thẳng.** Cạnh hình học nối các đoạn **giống nhau**. Cặp nhân quả viết khác hẳn nhau có thể không vượt τ. Phải đo trên W0.6 trước khi bật Deep Path mặc định.

### W2: router rule-based

| Cách | Đánh giá |
|---|---|
| **Rule-based (chọn)** | 0 LLM, tất định, test được, không cần dữ liệu huấn luyện |
| Embedding classifier | Cần ví dụ có nhãn; hiện không có |
| LLM classifier | Trái nguyên tắc zero-LLM; thêm latency và chi phí |

Text được chuẩn hoá bằng `_normalize_ascii` (bỏ dấu), nên cue tiếng Việt viết không dấu.

**Multi-hop (Deep)** khi có ít nhất một điều kiện:
- Cue tiếng Anh: `why`, `cause`, `because`, `related`, `affect`, `impact`, `depend`, `compare`, `between`, `lead to`.
- Cue tiếng Việt: `vì sao`, `tại sao`, `nguyên nhân`, `liên quan`, `ảnh hưởng`, `phụ thuộc`, `dẫn đến`, `so sánh`.
- Query chứa từ 2 identifier khác nhau trở lên (path, `snake_case`, issue key). Số phiên bản (`3.14`, `v1.0.2`) không tính.

**1-hop (Fast):** còn lại, gồm tra định nghĩa, tra theo key, query ngắn.

**Fallback to Fast:** không có embedder, không có cạnh, lỗi SQLite, hoặc neighbour dưới floor. Kết quả Fast không bao giờ bị Deep thay thế; neighbour chỉ **nối thêm vào cuối**. Quy tắc số lượng: ở cả route `fast` và `deep`, mọi item Fast mà `search()` chọn theo `top_k` đều có trong output (không ít hơn HEAD); neighbour là phần cộng thêm, không chiếm chỗ của item Fast. `search()` mặc định `route="fast"` để `priors.py:155` và CLI giữ hành vi cũ; hai MCP handler truyền `route="auto"`.

### W3: nén sau retrieval

**Reranker (không thêm dependency trước).** Giữ thứ tự RRF của Fast; neighbour xếp theo cosine(query, neighbour), bỏ dưới floor 0.50 (đề xuất). `score` của neighbour = score RRF của hit Fast cuối × cosine, cùng thang với Fast (khoảng 0.0x) và luôn thấp hơn mọi hit Fast; nếu để mặc định, `_row_to_item` cho 1.0 (`memory/semantic.py:99`). Nguồn gốc được trả ra bằng khoá `via: "graph"` thêm vào `_memory_item_payload` (`mcp/handlers/base.py:61-71`), vì hàm này hiện không xuất metadata. Cross-encoder của `fastembed` chỉ xét sau khi có W0.6 **[VERIFY]**.

**Byte budget.** Cap tổng là cap egress thật của từng tool (`_budget_for`, `mcp/tools.py:412-421`), đo trên **JSON đã serialize**, đúng thước đo của `_shape_output`. Vượt cap thì `_fit` cắt đều nội dung, không bỏ item. Ledger chỉ ghi những gì đã lọt cap, nên egress không cắt thêm.

| Hạng mục | Đề xuất | HEAD |
|---|---|---|
| MCP search mặc định | 16,384 B JSON (giữ); vượt thì cắt đều, không bỏ item | 16,384 B; giữ đầu, bỏ đuôi |
| MCP search expanded, `agent_context_prepare` | 49,152 B JSON (giữ) | 49,152 B |
| Content mỗi item khi expanded (gồm parent) | 4,096 B | content + parent tới 32,768 B |
| Neighbour từ Deep | tối đa 5 item, tổng content 4,096 B chia đều; tối đa 2 mỗi seed, 3 seed | chưa có |
| CLI `memory search` | 3,072 B, không đổi | 3,072 B |

**Ví dụ số học (expanded).** Rank 4-5 bị `search()` kẹp 200 ký tự kể cả khi expanded (`memory/semantic.py:454-459`): content Fast tối đa 3 × 4,096 + 2 × 800 (200 ký tự, mỗi ký tự tối đa 4 B) = 13,888 B; neighbour cộng thêm tối đa 4,096 B; tổng 17,984 B, còn 31,168 B cho JSON escape và khung trước cap 49,152. Neighbour không tranh chỗ với item Fast. Riêng `agent_context_prepare`, skill full instructions cũng nằm trong cap này; nếu vượt, `_fit` chia đều cả item lẫn skill, không bỏ cái nào.

**Ví dụ số học (mặc định, tính tay, không chạy).** Item Fast rank 1-3 mỗi item khoảng 5,900 B JSON; rank 4-5 đã bị kẹp 200 ký tự nên khoảng 400 B JSON (ASCII); 5 neighbour khoảng 1,100 B JSON. Tổng khoảng 24,000 B > 16,384. `_fit` có 16,384 - 2×10 = 16,364 B: 7 item nhỏ giữ nguyên (800 + 5,500 = 6,300 B), 3 item đầu chia phần còn lại, khoảng 3,354 B mỗi item. Cả 10 item còn lại.

**Fast Path thay đổi (cần người dùng biết).**
1. Mặc định: payload vượt 16,384 B không còn mất item đuôi mà mọi item bị cắt ngắn hơn. Thứ tự đổi sang sandwich, kể cả khi dưới cap.
2. Expanded: mỗi item tối đa 4,096 B. Với đúng một parent 40 KB, HEAD trả khoảng 33 KB, đề xuất trả khoảng 4 KB: phần còn lại của parent **không** có trong lượt đó.
3. `search()` được gọi với `max_bytes=sys.maxsize` từ cả hai handler; việc cắt chuyển hết về hook.

Quy tắc chung của người dùng nêu payload memory < 3 KB; các mức trên đều cao hơn và cần người dùng quyết.

**Sandwich order.** Cap trước, mask sau, cuối cùng xếp `[r0, r2..., r1]`. Sandwich chuyển khỏi `context.py:159-163` vào hook để không xếp hai lần.

**Observation Masking (đề xuất):**
- Chỉ khi host gửi `session_id` (đã quảng bá là tuỳ chọn trên mọi tool, `mcp/tools.py:28-43`).
- Mask item đã gửi trong **3** lượt search gần nhất của session, cùng `item_id` và sha256, content > **1,024 B**, **không** mask rank 1.
- Stub giữ **200** ký tự đầu (`INSIGHT_MAX_CHARS`) kèm `[MASKED]`. Ledger tối đa **200** entry mỗi session.
- `mask: false` để lấy lại bản không mask (vẫn chịu cap), ví dụ sau khi host đã compact.
- Ledger ghi sau khi cap, từ đúng content được gửi. `session_id` không phải chuỗi thì bỏ qua ledger; lỗi ledger in WARN và search vẫn trả kết quả. Ledger hỏng **không bao giờ được tự sửa**: transaction rollback nên `data_json` giữ nguyên, mọi lượt sau của session đó in WARN và không mask cho tới khi sửa hoặc xoá dòng `sessions` bằng tay.

**Server không thể mask message mà host đã giữ.** Masking chỉ làm nhỏ output **tương lai**.

---

## Phần 3: Pitfalls

| Pitfall | Trigger | Effect | Mitigation | Detection Signal |
|---|---|---|---|---|
| 1-hop precision loss | Cạnh τ quá thấp, node hub. **Chưa tới được** (chưa có đồ thị) | Item nhiễu chiếm budget | Neighbour chỉ nối đuôi; floor; tối đa 2 mỗi seed | Precision@k trên W0.6 giảm; cosine neighbour trung bình thấp |
| Token overflow from unbounded clusters | Mở rộng nhiều hop hoặc connected components. Dạng đồ thị **chưa tới được**; overflow do parent **tới được hôm nay** | Mất item rank thấp | Chỉ 1 hop; cap ở W3 | Marker `_truncated` / `[TRUNCATED]`; event `budget_violation` (`mcp/tools.py:400-407`) **chỉ phát khi bật events** (`mcp/tools.py:345`) |
| Masked but never delivered | Ledger ghi trước khi bị cắt tiếp (egress giữ đầu, bỏ đuôi; sandwich đặt rank 2 ở đuôi). Xảy ra với bản thiết kế trước của hook | Lượt sau mask item host chưa từng nhận: mất hẳn thông tin | Cap trên JSON theo đúng cap egress **trước** khi ghi ledger; không thêm bước cắt nào sau hook | Test hai lượt: mọi `item_id` bị mask ở lượt 2 phải có trong output lượt 1 |
| Parent bị cắt còn 4 KB | Expanded với ít item, parent lớn. **Chưa tới được** | Mất chi tiết trace mà HEAD còn trả | Người dùng quyết `ITEM_B` (Open Question 7) | Marker `[TRUNCATED]` trong item expanded |
| Latency regression | Store khoảng 10k: scan 249 ms (**tới được** khi store lớn); W1 thêm scan khi ghi | Search và ingest chậm; writer khác gặp `database is locked` (`busy_timeout` 5 s, `storage/sqlite_store.py:42`) | Nạp vector một lần mỗi transaction; đo p95; ANN sau | Thời gian `record_rrf_search`; lỗi lock |
| Stale edges after delete/edit | Edit/xoá không dọn cạnh. Cạnh **chưa tới được**; vector stale **tới được hôm nay** | Kéo về item sai hoặc đã xoá | Trigger; xoá tường minh; JOIN `memories` khi đọc | Đếm cạnh mồ côi = 0 |
| Router misclassification | Cue thiếu hoặc query mơ hồ. **Chưa tới được** | Deep thừa (chậm, nhiễu) hoặc thiếu | Deep chỉ cộng thêm; log route; mở rộng cue theo dữ liệu | Tỷ lệ Deep trả 0 neighbour |
| Embedding-model drift | Đổi `MODEL` (`memory/embedder.py:9`) hoặc DB dùng chung giữa hai bản cài. **Tới được hôm nay** | Cosine vô nghĩa, không báo lỗi | Model stamp; so chiều; backfill | `SELECT model, length(vec), COUNT(*) ... GROUP BY` có hơn một nhóm |
| Cross-checkout leak | Root ngoài git hoặc `all: true` (`mcp/handlers/base.py:55-57`); item không có tag hiện ở mọi checkout (`:58`). **Tới được hôm nay** | Memory của project khác vào prompt; cạnh có thể khuếch đại | Cạnh chỉ cùng checkout; lọc lại bằng `_checkout_clause` | Test: neighbour khác checkout = 0 |
| Vectors absent | Không có `fastembed` hoặc `AGENT_SYSTEM_NO_EMBED=1` (`memory/embedder.py:28-37`). **Tới được hôm nay** | Không có cạnh kNN; Deep rỗng | Fallback Fast; cảnh báo một lần; backfill | Số dòng `memories` không có vector > 0 |

---

## Phần 4: Hybrid flow

```mermaid
flowchart TD
  Q["query"] --> R{"Router"}
  R -->|fast| F["Fast: FTS5 + cosine + RRF"]
  R -->|deep| F2["Fast"]
  F2 --> D["Deep: 1-hop neighbours"]
  F --> MG["Merge"]
  F2 --> MG
  D --> MG
  D -. error or empty .-> MG
  MG --> RR["Rerank"]
  RR --> BC["Budget Cap"]
  BC --> OM["Observation Masking"]
  OM --> PA["Prompt Assembly"]
```

### Pseudo-code skeleton

Khung thiết kế theo chữ ký và schema thật. **Chỉ được chạy trong các kịch bản ở mục "Kịch bản đã chạy" trên bản sao tạm của `3d89c34`; chưa từng chạy trong repo thật.**

Thiết kế đầy đủ giả định W0.1 và dedupe parent (W0.4) đã xong; các kịch bản **không** cài hai việc này (ingest qua đường `memory_only` sẵn có).

Bốn khối, mỗi khối một file. Chiều import: `mcp/handlers` -> `memory/semantic` -> `memory/graph` -> `memory/embedder`; `storage` không import gì của `memory` hay `mcp`, nên không có vòng.

**1. `storage/sqlite_store.py`: mọi bước schema và data, đánh số một lần (ADR 0004).** Mở DB đã migrate chỉ đọc `PRAGMA user_version`, không xin write lock.

| Số | Bước | Loại | Đi cùng |
|---|---|---|---|
| 1 | Baseline: thân `_init` hiện tại (`storage/sqlite_store.py:98-194`), gồm vòng `ALTER` | schema | W0.0 |
| 2 | Copy `memories` sang `semantic_memories` (DB-1; cùng điều kiện với `memory/semantic.py:150-176`, hàm đó giữ nguyên) | data | W0.0 |
| 3 | `memory_vectors.model` | schema | W0.3 |
| 4 | Đổi id các chunk `doc:` đã bị insight ghi đè sang `ins-...`, đánh dấu tài liệu cần ingest lại | data | W0.7 |
| 5 | `memory_edges`, index, 2 trigger | schema | W1 |

Đợt W0 phát hành `MIGRATIONS` gồm bước 1-4; W1 nối thêm bước 5. Bản cài cũ dùng chung DB vẫn có thể merge insight vào chunk tài liệu sau khi bước 4 đã chạy (bước 4 chỉ chạy một lần). Quy tắc "DB mới hơn code thì từ chối ghi" (`../docs/DATABASE_DESIGN.md:240`) chưa có trong khung này.

```python
# --- file: storage/sqlite_store.py (add `import uuid`; the rest is already imported) ---

def _m1_baseline(cur: sqlite3.Cursor) -> None:
    ...   # body of today's nested `_init`, moved here unchanged

def _m2_legacy_rows(cur: sqlite3.Cursor) -> None:
    legacy = cur.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    if legacy == 0 or cur.execute("SELECT COUNT(*) FROM semantic_memories").fetchone()[0] >= legacy:
        return
    cur.execute(
        "INSERT OR IGNORE INTO semantic_memories "
        "(item_id, content, source_task_id, source_issue_key, reinforcement_count, metadata_json, updated_at) "
        "SELECT item_id, content, "
        "COALESCE(json_extract(metadata_json, '$.task_id'), json_extract(metadata_json, '$.source_task_id')), "
        "json_extract(metadata_json, '$.issue_key'), 1, metadata_json, timestamp FROM memories"
    )

def _m3_vector_model(cur: sqlite3.Cursor) -> None:
    cur.execute("ALTER TABLE memory_vectors ADD COLUMN model TEXT")

def _m4_unmerge_doc_chunks(cur: sqlite3.Cursor) -> None:
    """A `doc:` row of an ingested document that lost its `source` was overwritten by an insight."""
    if cur.execute("SELECT 1 FROM checkout_documents LIMIT 1").fetchone() is None:
        return   # nothing ingested; also keeps a stripped legacy semantic_memories from blocking every open
    rows = cur.execute(
        "SELECT s.item_id, d.checkout, d.rel_doc FROM semantic_memories s JOIN checkout_documents d "
        "ON d.checkout = json_extract(s.metadata_json, '$.checkout') AND instr(s.item_id, d.rel_doc || ':') > 0 "
        "WHERE s.item_id LIKE 'doc:%' AND json_extract(s.metadata_json, '$.source') IS NULL"
    ).fetchall()
    fts = cur.execute("SELECT 1 FROM sqlite_master WHERE name = 'semantic_fts'").fetchone()
    tables = ["semantic_memories", "memories", "memory_vectors", *(["semantic_fts"] if fts else [])]
    renamed: dict[str, str] = {}
    for old, checkout, rel in rows:
        if old not in renamed:
            renamed[old] = f"ins-{uuid.uuid4().hex[:12]}"
            for table in tables:
                cur.execute(f"UPDATE {table} SET item_id = ? WHERE item_id = ?", (renamed[old], old))
            cur.execute(   # else _clear_document still owns the row through the document's task id
                "UPDATE semantic_memories SET source_task_id = COALESCE(json_extract(metadata_json, "
                "'$.source_task_id'), json_extract(metadata_json, '$.task_id')) WHERE item_id = ?",
                (renamed[old],),
            )
        # '' matches no file: the next ingest writes the lost chunk back.
        cur.execute("UPDATE checkout_documents SET fingerprint = '' WHERE checkout = ? AND rel_doc = ?", (checkout, rel))

def _m5_graph(cur: sqlite3.Cursor) -> None:
    cur.execute("CREATE TABLE memory_edges (src TEXT NOT NULL, dst TEXT NOT NULL, kind TEXT NOT NULL, "
                "weight REAL NOT NULL, model TEXT NOT NULL, PRIMARY KEY (src, dst, kind))")
    cur.execute("CREATE INDEX idx_edges_dst ON memory_edges(dst)")
    for name, event, row in (("edges_vec_ins", "INSERT", "NEW"), ("edges_vec_del", "DELETE", "OLD")):
        cur.execute(f"CREATE TRIGGER {name} AFTER {event} ON memory_vectors BEGIN "
                    f"DELETE FROM memory_edges WHERE src = {row}.item_id OR dst = {row}.item_id; END")

MIGRATIONS = (_m1_baseline, _m2_legacy_rows, _m3_vector_model, _m4_unmerge_doc_chunks, _m5_graph)  # number = position

def _user_version(cur: sqlite3.Cursor) -> int:
    return cur.execute("PRAGMA user_version").fetchone()[0]

class SQLiteStore:   # only _init_db changes
    def _init_db(self) -> None:
        if self.execute_with_retry(_user_version) >= len(MIGRATIONS):
            return                                     # a plain read: a held write lock does not block it

        def _migrate(cur: sqlite3.Cursor) -> None:
            have = _user_version(cur)                  # again, now under the lock: another process may be done
            for number, step in enumerate(MIGRATIONS[have:], start=have + 1):
                step(cur)
                cur.execute(f"PRAGMA user_version = {number}")

        self.execute_with_retry(_migrate, immediate=True)
```

**2. `memory/graph.py` (file mới): W1.**

```python
# --- file: memory/graph.py ---
from __future__ import annotations

import json
import sqlite3

from agent_system.memory import embedder
from agent_system.storage.sqlite_store import SQLiteStore

K, TAU, ADJ_WEIGHT = 8, 0.75, 0.80                  # proposals, uncalibrated

def HOOK_INDEX_GRAPH(cur: sqlite3.Cursor, item_ids: list[str], checkout: str | None,
                     adjacent: bool = False) -> None:
    """Call inside the write transaction, AFTER all vectors of item_ids are written."""
    rows = cur.execute(
        "SELECT v.item_id, v.vec FROM memory_vectors v JOIN memories m ON m.item_id = v.item_id "
        "WHERE v.model = ? AND json_extract(m.metadata_json, '$.checkout') IS ?",
        (embedder.MODEL, checkout),
    ).fetchall()
    pool = {r["item_id"]: embedder.unpack(r["vec"]) for r in rows}   # loaded once per call
    edges: list[tuple[str, str, str, float, str]] = []
    for src in item_ids:
        vec = pool.get(src)
        if vec is None:
            continue
        sims = sorted(((embedder.cosine(vec, v), dst) for dst, v in pool.items()
                       if dst != src and len(v) == len(vec)), reverse=True)[:K]
        for w, dst in sims:
            if w >= TAU:
                edges += [(src, dst, "knn", w, embedder.MODEL), (dst, src, "knn", w, embedder.MODEL)]
    if adjacent:   # item_ids are the chunks of ONE document, in order
        for a, b in zip(item_ids, item_ids[1:]):
            if a in pool and b in pool:
                edges += [(a, b, "adjacent", ADJ_WEIGHT, embedder.MODEL),
                          (b, a, "adjacent", ADJ_WEIGHT, embedder.MODEL)]
    cur.executemany("INSERT OR REPLACE INTO memory_edges(src,dst,kind,weight,model) VALUES(?,?,?,?,?)", edges)

def HOOK_REBUILD_GRAPH(cur: sqlite3.Cursor, checkout: str | None) -> int:
    """Replace the edges of ONE checkout inside one immediate transaction. Returns the number of
    brownfield_doc rows that got no adjacency (no `source` or no `:<int>` suffix)."""
    scope = "SELECT item_id FROM memories WHERE json_extract(metadata_json, '$.checkout') IS ?"
    cur.execute(f"DELETE FROM memory_edges WHERE src IN ({scope}) OR dst IN ({scope})", (checkout, checkout))
    docs: dict[str, list[tuple[int, str]]] = {}
    other: list[str] = []
    skipped = 0
    for r in cur.execute("SELECT item_id, category, metadata_json FROM memories "
                         "WHERE json_extract(metadata_json, '$.checkout') IS ?", (checkout,)).fetchall():
        if r["category"] == "brownfield_doc":
            source = json.loads(r["metadata_json"]).get("source")
            _, sep, idx = r["item_id"].rpartition(":")
            if isinstance(source, str) and sep and idx.isdecimal():
                docs.setdefault(source, []).append((int(idx), r["item_id"]))
                continue
            skipped += 1
        other.append(r["item_id"])                   # kNN edges only
    HOOK_INDEX_GRAPH(cur, other, checkout)
    for chunks in docs.values():
        HOOK_INDEX_GRAPH(cur, [item for _, item in sorted(chunks)], checkout, adjacent=True)
    return skipped

def rebuild_all(store: SQLiteStore) -> int:
    """Body of the explicit offline command (proposed: `agent-system memory rebuild-graph`)."""
    scopes = store.execute_with_retry(lambda cur: [r[0] for r in cur.execute(
        "SELECT DISTINCT json_extract(metadata_json, '$.checkout') FROM memories").fetchall()])
    return sum(store.execute_with_retry(lambda cur, c=c: HOOK_REBUILD_GRAPH(cur, c), immediate=True)
               for c in scopes)
```

**3. `memory/semantic.py`: W2.**

```python
# --- file: memory/semantic.py (additions; re, sqlite3, embedder, StructuralTruncator already imported) ---
from agent_system.memory.graph import HOOK_INDEX_GRAPH, K

FLOOR, GRAPH_B = 0.50, 4_096                        # proposals; GRAPH_B = all neighbours together

_DEEP_CUES = re.compile(
    r"\b(why|cause\w*|because|related|affect\w*|impact\w*|depend\w*|compare|between|leads? to|"
    r"vi sao|tai sao|nguyen nhan|lien quan|anh huong|phu thuoc|dan den|so sanh)\b")
# The lookahead keeps version numbers (3.14, v1.0.2) from counting as identifiers.
_IDENT = re.compile(r"\b(?!v?\d+(?:\.\d+)*\b)(?:\w+(?:[./]\w+)+|\w+_\w+|[A-Z]{2,}-\d+)\b")

def HOOK_ROUTER(query: str) -> str:
    if _DEEP_CUES.search(_normalize_ascii(query)) or len(set(_IDENT.findall(query))) >= 2:
        return "deep"
    return "fast"

def _deep_expand(self: SemanticMemory, query: str, results: list, category: str | None, scope: dict) -> list:
    """Neighbours of the top 3 Fast hits, to be appended after `results`."""
    qv = embedder.embed([query], query=True) if results else None   # ponytail: embeds twice; pass qv down if slow
    if not qv:
        return []
    sql = ("SELECT m.item_id, m.category, m.content, m.timestamp, m.metadata_json, v.vec "
           "FROM memory_edges e JOIN memories m ON m.item_id = e.dst "
           "JOIN memory_vectors v ON v.item_id = e.dst WHERE e.src = ? AND v.model = ?")
    extra: list = []
    if category:
        sql += " AND m.category = ?"
        extra.append(category)
    if scope:
        sql += " AND " + _checkout_clause("json_extract(m.metadata_json, '$.checkout')", scope["untagged"])
        extra.append(scope["checkout"])
    sql += " ORDER BY e.weight DESC LIMIT ?"

    def _load(cur: sqlite3.Cursor) -> list[tuple[float, sqlite3.Row]]:
        found: list[tuple[float, sqlite3.Row]] = []
        taken = {r.item_id for r in results}
        for seed in results[:3]:
            n = 0
            for r in cur.execute(sql, [seed.item_id, embedder.MODEL, *extra, K]).fetchall():
                if r["item_id"] in taken:
                    continue
                sim = embedder.cosine(qv[0], embedder.unpack(r["vec"]))
                if sim >= FLOOR:
                    found.append((sim, r))
                    taken.add(r["item_id"])
                    n += 1
                if n == 2:
                    break
        return found

    found = sorted(self.store.execute_with_retry(_load), key=lambda x: x[0], reverse=True)[:5]
    out = []
    for sim, row in found:
        item = _row_to_item(row)
        item.content = StructuralTruncator.truncate_text(item.content, max_bytes=GRAPH_B // len(found))
        item.score = round(results[-1].score * sim, 6)     # RRF scale, below every Fast hit
        item.metadata = {**item.metadata, "via": "graph"}
        out.append(item)
    return out
```

**4. `mcp/handlers/context.py`: W3 (cùng chỗ với `_fit`; `mcp/handlers/memory.py` import từ đây).**

```python
# --- file: mcp/handlers/context.py (additions; json, sys, _fit, _size, ContextBudget already there) ---
import hashlib
import time

ITEM_B = 4_096                                      # content per expanded item

def HOOK_CAP_ITEMS(items: list[dict], cap: int) -> list[dict]:
    """cap = the tool's own egress cap, measured on serialized JSON. No item is dropped."""
    item_b = ITEM_B if cap == ContextBudget.MCP_EXPANDED_BYTES else cap
    items = [{**it, "content": StructuralTruncator.truncate_text(it["content"], max_bytes=item_b)} for it in items]
    return items if _size(items) <= cap else _fit(items, cap - 2 * len(items))   # 2: brackets and ", "

def HOOK_POST_RETRIEVAL(items: list[dict], session_id: object, store, mask: bool = True) -> list[dict]:
    """items: rank order, ALREADY inside the egress cap, so the ledger records only what is sent."""
    def _apply(cur: sqlite3.Cursor) -> list[dict]:       # may be retried: never mutate `items`
        out = [dict(it) for it in items]
        row = cur.execute("SELECT data_json, created_at FROM sessions WHERE session_id = ?",
                          (session_id,)).fetchone()
        data = json.loads(row["data_json"]) if row else {}
        ledger = data.get("delivered", {"call": 0, "items": {}})
        ledger["call"] += 1
        for rank, it in enumerate(out):
            digest = hashlib.sha256(it["content"].encode("utf-8")).hexdigest()
            prev = ledger["items"].get(it["item_id"])
            repeat = prev is not None and prev[0] == digest and ledger["call"] - prev[1] <= 3
            if repeat and rank > 0 and len(it["content"].encode("utf-8")) > 1024:
                it["content"] = it["content"][: ContextBudget.INSIGHT_MAX_CHARS] + " [MASKED]"
                continue                                 # keep the call number of the last FULL delivery
            ledger["items"].pop(it["item_id"], None)
            ledger["items"][it["item_id"]] = [digest, ledger["call"]]
        ledger["items"] = dict(list(ledger["items"].items())[-200:])
        data["delivered"] = ledger
        now = time.time()
        cur.execute("INSERT OR REPLACE INTO sessions(session_id,data_json,created_at,updated_at) VALUES(?,?,?,?)",
                    (session_id, json.dumps(data), row["created_at"] if row else now, now))
        return out

    if mask and isinstance(session_id, str) and session_id.strip():   # non-str: no ledger, no error
        try:
            items = store.execute_with_retry(_apply, immediate=True)
        except Exception as exc:                          # the ledger never breaks a search
            print(f"[agent_system] WARN: delivery ledger failed: {exc}", file=sys.stderr)
    return [items[0], *items[2:], items[1]] if len(items) > 2 else items   # sandwich: rank 2 last
```

**Call sites** (memory/semantic, sdk/ingestion, mcp/handlers):

```python
# SemanticMemory._dedupe_or_none._scan: add "AND item_id NOT LIKE 'doc:%'" to the WHERE clause.
# A) SemanticMemory.index_document: _persist runs with immediate=True; the separate memory_vectors write
#    (semantic.py:322-329) moves to the end of _persist:
#        if embedding_blob is not None:
#            cur.execute("UPDATE semantic_memories SET embedding=? WHERE item_id=?", (embedding_blob, canonical_id))
#            cur.execute("INSERT OR REPLACE INTO memory_vectors(item_id,vec,model) VALUES(?,?,?)",
#                        (canonical_id, embedding_blob, embedder.MODEL))
#        else:
#            cur.execute("DELETE FROM memory_vectors WHERE item_id=?", (canonical_id,))
#        HOOK_INDEX_GRAPH(cur, [canonical_id], meta.get("checkout"))
# B) KnowledgeIngester._write_document: add model to the vector INSERT. After it, in the same transaction:
#        HOOK_INDEX_GRAPH(cur, [f"doc:{prefix}{rel}:{i}" for i in range(len(chunks))], checkout, adjacent=True)
# C) KnowledgeIngester._clear_document, BEFORE deleting semantic_memories rows:
#        cur.execute(f"DELETE FROM memory_edges WHERE src IN ({items}) OR dst IN ({items})", (parent, parent))
# D) SemanticMemory.search(..., route: str = "fast"), after the Fast loop and before _truncate_results:
#        if (HOOK_ROUTER(query) if route == "auto" else route) == "deep":
#            try:
#                results += _deep_expand(self, query, results, category, scope)
#            except (sqlite3.Error, ValueError):
#                pass                                   # fall back to Fast
# E) HandlerBase._memory_item_payload: add
#        **({"via": r.metadata["via"]} if r.metadata.get("via") else {})
# F) MemoryHandlers._tool_agent_memory_search: search(..., max_bytes=sys.maxsize, route="auto"), then
#        items = HOOK_CAP_ITEMS([self._memory_item_payload(r) for r in results],
#                               self._budget_for("agent_memory_search", args))
#        return HOOK_POST_RETRIEVAL(items, args.get("session_id"), self.store, args.get("mask") is not False)
# G) ContextHandlers._tool_agent_context_prepare: search(..., route="auto"); replace the sandwich
#    (context.py:159-163) with
#        if expand_parents:
#            items = [{**i, "content": StructuralTruncator.truncate_text(i["content"], max_bytes=ITEM_B)} for i in items]
#    keep the existing _fit block, and AFTER it:
#        items = HOOK_POST_RETRIEVAL(items, args.get("session_id"), self.store, args.get("mask") is not False)
# H) New offline command `agent-system memory rebuild-graph` (cli): print rebuild_all(store) as the skipped-row count.
# "mask" is a new optional boolean in both tool schemas (mcp/tools.py).
```

### Kịch bản đã chạy

S1-S4 chạy trên **bản trước** của khung (một module duy nhất, migration đồ thị mang số 3); code W2/W3 không đổi, nhưng S1-S4 chưa chạy lại trên bố cục bốn file. S5-S8 chạy trên bố cục hiện tại.

Môi trường: `git archive 3d89c34` vào thư mục `mktemp -d`, HOME và `AGENT_SYSTEM_DB_DIR` riêng, `AGENT_SYSTEM_LLM_PATCH=0`, `.venv/bin/python`, model có sẵn trong cache (`HF_HUB_OFFLINE=1`). Module trên được trích từ khối code này và nối vào bản sao theo call site A-G. Dữ liệu synthetic. Mỗi ô là output của `dispatch` (byte JSON, số item).

**S1:** 5 insight JSON khoảng 3,900 B, `agent_memory_search` mặc định, cùng `session_id`, hai lượt. Rank 4-5 bị HEAD kẹp 200 ký tự (`memory/semantic.py:454-459`).

| Lượt | HEAD | Với pseudo-code |
|---|---|---|
| 1 | 16,296 B, 3 item (`m0`, `m1`, `m2`), "2 omitted" | 16,384 B, 5 item (`m0`, `m2`, `m3`, `m4`, `m1`) |
| 2 | giống lượt 1 | 6,869 B, 5 item; `m2`, `m1` được mask |
| Item bị mask mà chưa từng gửi | không có | không có |
| `session_id=123` | không lỗi | không lỗi, không mask |
| Ledger hỏng (`delivered: 5`) | không áp dụng | 5 item, stderr: `WARN: delivery ledger failed` |

**S2:** 8 item, mỗi item một parent trace 40 KB riêng (8 vector, 56 cạnh).

| Call | HEAD, query fast | Mới, fast | HEAD, query deep | Mới, deep |
|---|---|---|---|---|
| search `expand_parents` | 33,855 B, 1 item | 13,421 B, 5 item | 33,871 B, 1 item | 14,119 B, 8 item (3 `via: graph`) |
| search mặc định | 1,078 B, 5 item | 1,078 B, 5 item | 1,079 B, 5 item | 1,776 B, 8 item (3 `via: graph`) |
| `context_prepare` | 49,059 B, 5 item | 13,579 B, 5 item | 49,073 B, 5 item | 14,290 B, 8 item (3 `via: graph`) |

**S3 (expanded, một parent 40 KB):**

| Call | HEAD | Mới |
|---|---|---|
| search `expand_parents` | 33,826 B, content 32,831 B | 4,346 B, content 4,088 B |
| `context_prepare` | 33,984 B (fast), 33,997 B (deep) | 4,503 B (fast), 4,516 B (deep) |

**S4 (dedup merge và rebuild):** HEAD: re-ingest sau khi sửa doc ném `IntegrityError UNIQUE constraint failed: semantic_memories.item_id`. Mới: insight thành dòng `ins-1` riêng, re-ingest trả `(2, 0, 0)`, `user_version` = 3 (bố cục hiện tại là 5, xem S6), cạnh `adjacent` 2 và `knn` 2; xoá hết cạnh rồi `HOOK_REBUILD_GRAPH` trả lại đúng 2 + 2. Router: `upgrade 3.14 and v1.0.2` và `python 3.14 release` là fast; `compare a and b`, `read a/b.py and foo_bar` là deep.

**S5 (mở DB đã migrate khi connection khác giữ write lock):** CLI `memory search` trên DB `user_version` = 5: exit 0, 0.9 s, có kết quả (HEAD cùng điều kiện: exit 0, 1.3 s).

**S6 (migration):** DB tạo bằng HEAD (ingest, rồi một insight trùng nội dung bị merge vào chunk `docs/a.md:0`; HEAD sửa doc rồi ingest lại ném `IntegrityError`). Mở bằng code mới: `user_version` = 5, `memory_vectors` có cột `model`, dòng bị ghi đè đổi thành `ins-*`, fingerprint của `docs/a.md` thành `''`; ingest tiếp (file không đổi) trả `(2, 1, 0)` và chunk 0 trở lại; sửa doc rồi ingest trả `(3, 1, 0)`. DB mới: `user_version` = 5, ingest `(3, 0, 0)`, cạnh `adjacent` 2 và `knn` 6. Trên DB HEAD, hai lần mở chạy đúng các bước `[1, 2, 3, 4, 5]`, mỗi bước một lần; phát hành W0 (1-4) rồi W1 chỉ chạy thêm `[5]`.

**S7 (rebuild; hai checkout, vector synthetic 384 chiều):**

| Thay đổi | Trước (`/one`) | Sau rebuild `/one` | Build sạch | `/two` |
|---|---|---|---|---|
| τ 0.75 -> 0.85 | 514 cạnh | 142 (120 knn, 22 adjacent) | 142, trùng khớp | 508, không đổi |
| k 8 -> 2 | 514 cạnh | 184 (162 knn, 22 adjacent) | 184, trùng khớp | 508, không đổi |

Lỗi ném giữa rebuild: cạnh cũ còn nguyên. Một lần rebuild checkout 730 dòng giữ lock 9.1-9.4 s (hai lần đo).

**S8 (`brownfield_doc` lẻ):** dòng ghi bằng CLI `--category brownfield_doc` (không `source`): rebuild không lỗi, `skipped rows = 1`. Thêm một dòng `source` nhưng id không có hậu tố `:<int>`: `skipped rows = 2`, hai dòng này chỉ có cạnh `knn`, còn tài liệu hai chunk đúng dạng vẫn có cạnh `adjacent`.

Chưa chạy: `AGENT_SYSTEM_NO_EMBED=1`, DB cũ có dữ liệu thật, ghi đồng thời lúc migrate, `all: true`, lệnh CLI `rebuild-graph` và tham số `mask` trong tool schema (chưa nối).

### Test hiện có sẽ cần sửa

Danh sách lấy từ một lần chạy cả suite trên bản đã nối (5,297 passed, 11 failed, 66 skipped, 1 xfailed), rồi chạy lại 6 file test liên quan sau khi thêm điều kiện đầu `_m4_unmerge_doc_chunks` (376 passed, 7 failed, đúng 7 test dưới đây). Lần chạy cả suite còn lộ `test_misc_killers_r6.py::test_doctor_legacy_semantic_table_reports_missing_columns`: migration 4 ném lỗi trên bảng legacy thiếu cột; điều kiện đầu đó đã sửa.

| Test (`tests/`) | Lý do |
|---|---|
| `test_mcp_handlers_killers_r5.py::test_context_payload_that_fits_is_not_cut` | `ITEM_B` cắt item expanded ở 4,096 B |
| `test_mcp_handlers_killers_r5.py::test_context_cut_uses_the_room_when_only_the_tail_escapes` | như trên: `bytes_used` 4,315, không còn gần 49,152 |
| `test_mcp_handlers_killers_r5.py::test_context_fuzz_sizes_and_escapes_drops_no_item` | như trên: có `[TRUNCATED]` khi `bytes_used` dưới 90% cap |
| `test_mcp_tools.py::test_memory_search_large_output_valid_json_beyond_3kb` | parent cộng content bị cắt ở `ITEM_B` |
| `test_misc_killers_r6.py::test_search_low_rank_items_are_clamped_to_insight_size` | sandwich: rank 2 về cuối, nên `rows[3:]` không còn là rank 4+ |
| `test_sqlite_store_killers.py::test_schema_has_exact_tables_and_indexes` | thêm index `idx_edges_dst` |
| `test_v051_safe_bootstrap.py::test_shared_db_upgrade_and_embedding_work` | test `DROP TABLE checkout_documents` trên DB đã ở version 5 rồi mở lại; DB đã migrate không còn chạy `CREATE IF NOT EXISTS` mỗi lần mở. Test cần tự dựng DB cũ (chạy `MIGRATIONS[0]` trên connection thô rồi mới `DROP`; sửa thử như vậy trong bản tạm thì pass). Chỉ đặt lại `user_version = 0` không được: migration 3 ném duplicate column |

Hệ quả của dòng cuối: bảng bị xoá tay trên DB đã migrate sẽ không tự được tạo lại (HEAD thì có).

Ba test fail còn lại của lần chạy cả suite không phải do khung này: `grephook/test_enclose.py::test_ctypes_fallback_when_pack_refuses_cache` fail cả trên HEAD với HOME scratch; `test_inbox.py::test_cli_inbox_add_creates_no_agent_db` và `::test_cli_inbox_import` chỉ fail trong lần chạy cả suite (`AGENT_SYSTEM_DB_DIR` của lần chạy đã có DB), chạy riêng thì pass.

### Incremental indexing notes

- Doc chunk id theo vị trí (`sdk/ingestion.py:352`): chèn một heading làm lệch id phía sau. An toàn vì cả document được xoá và ghi lại trong một transaction, cạnh đi theo. Ledger W3 so sha256 nên id tái dùng không bị mask nhầm.
- Item mới được nối hai chiều ngay; danh sách kNN của item cũ không được tính lại, nên bậc của node có thể vượt k. Đọc luôn có `LIMIT`.
- Đổi τ hoặc k: chạy lệnh rebuild offline (xoá cạnh theo checkout rồi dựng lại từ `memory_vectors`), không cần embed lại.
- Đổi model: embed lại, ghi stamp mới, dựng lại cạnh.
- Bản cài cũ dùng chung DB vẫn ghi `memory_vectors` không stamp: trigger dọn cạnh cũ, dòng đó chờ backfill.

---

## Open Questions [VERIFY]

1. "legacy RAG" có đúng là retrieval của repo này (P1) không?
2. Host đang chạy có đặt `AGENT_SYSTEM_DB_DIR` không, và dùng interpreter nào (có `fastembed` không)?
3. ~~`fastembed` có cắt input ở 512 token không?~~ Đã xác nhận: có. Còn lại: chunk cap của W0.5 đặt bao nhiêu token?
4. Nguyên nhân 10/226 vector kép khác nhau?
5. Người dùng cung cấp được failing queries và bộ query có nhãn không?
6. W0.1 đề xuất theo ADR 0004: ingest ghi DB global, `.agent/memory.db` chỉ là scan index dựng lại được, nên dữ liệu đã ingest ở đó chỉ cần ingest lại, không migrate. ADR không cần đổi. Người dùng có đồng ý chọn phương án này thay vì "search đọc cả hai" (cả hai được để ngỏ ở `docs/DATABASE_DESIGN.md` DB-2) không?
7. Chấp nhận `ITEM_B` = 4,096 B khi expanded (một parent 40 KB chỉ còn khoảng 4 KB, S3) và tổng content tối đa khoảng 17,984 B, cao hơn quy tắc < 3 KB, không?
8. Các thông tin GraphRAG Zero ở Header, kể cả tình trạng open source.

---

## RAG Last

**Findings**
- Critical: C1 (đọc 50,000 byte: `sdk/ingestion.py:259`), C3 (parent làm mất 6/7 item: `memory/semantic.py:672-673`), C6 (store split: `sdk/ingestion.py:118` so với `mcp/handlers/base.py:49`; vector stale: `memory/semantic.py:267-277`, `:243-246`; merge vào chunk làm re-ingest lỗi `IntegrityError`: `memory/semantic.py:267-277`, `sdk/ingestion.py:370-375`).
- Medium: C2, C4, C5. Worst offender: store split của `init --auto`.

**Windows**
- Thứ tự: W0 (gồm migration theo ADR 0004 và guard dedup) -> W1 (`memory_edges`, at index time) -> W2 (router rule-based, `route="auto"` chỉ ở MCP) -> W3 (budget, sandwich, masking). Phần cap của W3 có thể làm ngay cùng W0.4.
- Gate trước khi bật Deep mặc định: đo trên bộ query có nhãn; lợi ích của đồ thị hiện chưa được chứng minh.

**Pitfalls cần giữ**
- Tới được hôm nay: parent overflow, vector stale, model drift, cross-checkout leak, vectors absent.
- Đến cùng đồ thị: precision 1-hop, stale edges, router sai, writer lock.

**Pseudo-code pointers**
- `HOOK_INDEX_GRAPH`: `memory/semantic.py:261-329`, `sdk/ingestion.py:330-376`.
- `HOOK_ROUTER`: `memory/semantic.py:424-433`.
- `HOOK_CAP_ITEMS`, `HOOK_POST_RETRIEVAL`: `mcp/handlers/memory.py:34`, `mcp/handlers/context.py:157-163`.
- Các hook chỉ được chạy trong S1-S8 và test suite trên bản sao tạm, chưa từng chạy trong repo thật.

### Lỗ hổng còn lại sau GATE 2 (PASS)

Phát hiện của reviewer, chưa được sửa trong khung ở Phần 4.

- **a) Delivery ledger biến MCP search có `session_id` thành writer:** khi có lock đang bị giữ, thời gian chờ tăng từ 26.58 s lên 53.18 s nếu dùng `SessionManager` (từ 0 lên 26.58 s nếu không dùng). Cách sửa: ledger chỉ thử ghi một lần, ngắn.
- **b) Migration 4 bỏ sót chunk bị merge mà document đã bị xoá:** tạo lại đúng path đó sẽ ném `IntegrityError`. Lỗi này đã có sẵn ở HEAD, không mất thêm dữ liệu.
- **c) `rebuild-graph` trên DB vừa migrate dựng 0 cạnh mà không báo gì**, vì vector cũ có `model` NULL. Backfill chưa có pseudo-code hay lệnh. Lệnh nên in số dòng chưa được stamp.
- **d) `metadata_json` sai định dạng sẽ chặn việc mở store khi migration chạy** (chỉ xảy ra khi dữ liệu bị hỏng từ bên ngoài). Cần thêm guard `json_valid`.
- **e) `metadata_json` là SQL NULL làm rebuild ném `TypeError`:** dùng `json.loads(x or "{}")`.
- **f) Khối SQL ở W1 dùng `IF NOT EXISTS` và chỉ để minh hoạ;** `_m5_graph` mới là DDL chuẩn.

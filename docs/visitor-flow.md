# 导览和交接

## 名称的来源

标准矿物名称属于基本登记。俗名逐词登记出处、地域和展厅。局部俗名可覆盖更宽范围的俗名，标准标签始终有保留所有权。签发前先检查以下证据。

- 每个新增词被明确接受或拒绝。
- 同范围的相同归一拼写由一类矿物所有。
- 实体展签复核单记录的内容摘要等于当前候选版的摘要。
- 该草案源自现行版，且现行版没有被另一个签发替代。

发布后通过传承链回读签单。候选版仅两个馆内工位可见。旧签单照常存档，公开搜索使用现行签单。

## 如何解释一次访客查询

文本先做 Unicode NFKC、大小写和词元边界归一。中文允许连接词元，西文不跨单词内部找近似拼写。最长词条片段优先，退休词仍能识别为历史字样，但不指向矿物或更短词条。明确选了地域和厅时用适用范围。多种可能所有权时输出澄清范围及各自矿物代码。

识别后以当前展柜投影查实际标本。签名停展、闭厅、待过封和库存标本都不出在线方向。有多件时优先永久馆藏，再按厅柜号和标本号稳定排序。实际查询保存现行词典版、每个命中柜位的更新序列和柜位，预览只返回拟结果。使用旧单时历史仍可查，现场指引会复核词典、标本所在柜及展厅开放状态。

## 访客补句与线索撤回

同一个俗名（如 `glow spar`）可以由不同地域、展厅的同一条词义证据分别指向不同矿物。前台不另开查单，而是接着原 `search` 回执冻结的候选与证据认矿：

- 先有一条 `search` 查单（`request_id`），其 `original_candidates` 与 `original_resolution.spans[].entries` 是本轮认矿的固定范围；线索只能在这些候选内收窄，不能引入原单没有的矿物。
- `add-clue` 记录一条访客线索（`clue_id` 为稳定录入标识，`station` 记录工位，`text` 保存补句原文）。结构化 `region`/`hall` 优先；纯中文句子也会按注册地域码、厅码和常见中文厅名做确定性提取。线索可用 `source_ref` 直接引用原单中的词义证据卡。
- 一条线索同时给出地域和展厅时，必须由原单中**同一条**证据（同一个 `name_claims` 行的 region+hall 范围）支持；跨证据拼接（如 RIDGE 配 EAST-HALL）返回 `clue_ungrounded` 并列出可用证据。
- 多条线索按其共同承认的证据行求交：合得上的线索全部保留，当前判断收窄到剩余矿物；两个工位并发提交时由 SQLite 写锁串行化并按最新已提交线索复检，互斥的一方收到 `clue_conflict`，退回原因写明双方线索、工位、证据范围与矿物。需要一次提交两个工位时可用 `submit-clues` 批量合并：兼容项落库，冲突项在 `rejected_clues` 中逐条带 `code` 和缘由返回。
- `withdraw-clue` 只撤回指定 `clue_id`；该行保留为 `withdrawn` 墓碑，重算后仅由被它排除的候选回到判断中。重复以同一 `clue_id` 和同一内容重试原录入，返回现有线索且不复活、不新增记录；同 id 不同内容报 `clue_identity`。带 `Idempotency-Key` 的传输重试仍由网关去重。
- 当前判断只剩一种矿物时才查询当前柜位（`cabinet_checked=true`）；仍有多种时不查柜、`hits` 为空。唯一矿物若处于移交、库存或闭厅，`state` 为 `not_on_display` 并在 `message` 中直说原因，不编造柜位。
- `clarify`（别名 `read-clarification`、`clarify-search`、`clue-status`）返回同一查单的 `original_candidates`（原候选）与 `current_judgment`（当前判断、柜位投影和缘由），以及 `clues`/`active_clues`/`withdrawn_clues` 台账；`list-clues` 只读线索台账。

```sh
python3 -m app call search --body '{"request_id":"ASK-GLOW","query":"glow spar"}'
python3 -m app call add-clue --role operator --body '{"request_id":"ASK-GLOW","clue_id":"CLUE-R1","station":"STATION-A","text":"山脊北厅看到的","region":"RIDGE","hall":"NORTH-HALL"}'
python3 -m app call add-clue --role operator --body '{"request_id":"ASK-GLOW","clue_id":"CLUE-C1","station":"STATION-B","region":"COAST","hall":"EAST-HALL"}'
python3 -m app call withdraw-clue --role operator --body '{"request_id":"ASK-GLOW","clue_id":"CLUE-R1","reason":"访客改口"}'
python3 -m app call clarify --body '{"request_id":"ASK-GLOW"}'
```

## 常用命令

```sh
python3 -m app call browse-cabinets --body '{"hall":"NORTH-HALL"}'
python3 -m app call search --body '{"request_id":"ASK-V01","query":"lamp crystal","expected_edition":"GLOSS-01"}'
python3 -m app call print-directions --role operator --body '{"request_id":"ASK-V01","accession":"JG-F01","slip_ref":"SIGN-V01"}'
python3 -m app call read-directions --body '{"request_id":"ASK-V01"}'
```

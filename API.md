# captain-board 修改接口（给 CLI agent 用）

`server.py` 同时托管看板页面和 REST API。CLI agent 通过 HTTP 调用接口即可修改看板数据，
改完刷新页面立即生效（数据存在 `data.json` / `tracking-data.json`，页面运行时加载）。

## 启动

```bash
# 只读模式（默认，可安全用于线上发布）
python3 server.py

# 读写模式（本地给 CLI agent 修改数据用）
WRITES=1 python3 server.py

# 读写 + Token 校验（写操作需带 Authorization: Bearer xxx）
API_TOKEN=my-secret WRITES=1 python3 server.py
```

端口：默认 `8000`，可用环境变量 `PORT` 覆盖。

## Board 参数

所有接口默认操作主看板（产品队长），加 `?board=tracking` 操作埋点看板：

| board 值 | 数据文件 | 看板 |
|---|---|---|
| `main`（默认） | `data.json` | 产品队长 · 需求进度看板 |
| `tracking` | `tracking-data.json` | 埋点小队 · 埋点进度看板 |

## 接口一览

### 读接口（无需任何开关）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/data?board=main` | 整份看板数据（title / rows / weeks / business_order / dev_statuses） |
| GET | `/api/rows?board=main` | 需求列表，支持 `?ident=INN-1463`、`?status=测试中` 过滤 |
| GET | `/api/rows/INN-1463?board=main` | 单个需求（id 或 ident 均可） |
| GET | `/api/weeks?board=main` | 每周变化快照数组（0 为最新一周） |
| GET | `/api/weeks/0?board=main` | 某一周的快照 |

### 写接口（需 `WRITES=1` 启动）

| 方法 | 路径 | 说明 |
|---|---|---|
| PATCH | `/api/rows/INN-1463` | **最常用**：局部更新某个需求（深合并，dict 递归合并、list 整体替换） |
| POST | `/api/rows` | 新增需求（至少给 `name`；business 不在 business_order 会自动追加；新需求插到列表最前面） |
| DELETE | `/api/rows/INN-1463` | 删除需求 |
| PATCH | `/api/data` | 局部更新顶层字段（如 `title`、`business_order`） |
| PUT | `/api/data` | 整份替换看板数据（必须含 `rows` 数组，慎用） |
| PATCH | `/api/weeks/0` | 局部更新某周快照 |

写操作会自动更新 `generated_at`；每次写入前会把旧数据备份为 `data.json.bak` / `tracking-data.json.bak`，改错可手动回滚。

## CLI agent 常用示例

改状态：

```bash
curl -X PATCH http://localhost:8000/api/rows/INN-1463 \
  -H 'Content-Type: application/json' \
  -d '{"status": "开发中", "dev": {"status": "开发中"}}'
```

追加一条研发反馈：

```bash
curl -X PATCH http://localhost:8000/api/rows/INN-1463 \
  -H 'Content-Type: application/json' \
  -d '{"feedback": [{"at": "2026-11-12T10:00:00Z", "text": "联调中，预计下周提测"}]}'
```
（注意：`feedback` 是数组，PATCH 会整体替换；先 GET 取出原数组再追加。）

新增交付物：

```bash
curl -X PATCH http://localhost:8000/api/rows/INN-1463 \
  -H 'Content-Type: application/json' \
  -d '{"deliverables": {"PRD": {"ident": "INN-2400", "url": "https://multica.transsion-os.com/innovation/issues/INN-2400", "done_at": null}}}'
```

新增需求：

```bash
curl -X POST http://localhost:8000/api/rows \
  -H 'Content-Type: application/json' \
  -d '{"name": "新需求名称", "ident": "INN-3000", "url": "https://multica.transsion-os.com/innovation/issues/INN-3000", "business": "主题", "status": "待开发"}'
```

操作埋点看板：

```bash
curl "http://localhost:8000/api/data?board=tracking"
curl -X PATCH "http://localhost:8000/api/rows/TRACK-12?board=tracking" \
  -H 'Content-Type: application/json' -d '{"status": "已交付"}'
```

带 Token 时（`API_TOKEN=my-secret` 启动）：

```bash
curl -X PATCH http://localhost:8000/api/rows/INN-1463 \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer my-secret' \
  -d '{"status": "已交付"}'
```

## 数据字段速查（row）

```jsonc
{
  "id": "uuid",                // 主键，POST 时自动生成
  "ident": "INN-1463",         // Multica 编号，也可用来定位
  "url": "https://...",        // Multica 地址
  "business": "主题",           // 业务线（左侧合并单元格，business_order 决定排序）
  "name": "需求名",
  "status": "测试中",           // 状态胶囊；常用值见 dev_statuses / 各类"输出中"
  "squad": false,              // 是否小队
  "spent": {"PRD": 20370},     // 各交付物耗时（秒）
  "spent_total": 87890,        // 需求总输出时间（秒）
  "dev": {"at": "...", "status": "测试中", "sprint": "", "range": "", "note": ""},
  "feedback": [{"at": "...", "text": "..."}],
  "deliverables": {            // 交付物，键：PRD / UX / AI PRD
    "AI PRD": {"ident": "INN-2328", "url": "...", "done_at": null}
  },
  "figma": {"url": "...", "file": "...", "from": "...", "at": "..."},
  "figma_note": null,
  "demo": null,
  "created_at": "...", "last_activity": "..."
}
```

## 注意事项

- `weeks`（每周变化）是生成时的**预计算快照**，直接改 rows 不会同步到 weeks；需要更新某周就调 `PATCH /api/weeks/<i>`。
- 线上发布（WorkBuddy / 任何公网部署）请用**只读模式**默认启动，写接口只开放给本机 CLI agent；千万不要在公网开 `WRITES=1`。
- 页面必须通过 HTTP 访问（`http://localhost:8000`），直接双击打开 HTML 文件无法加载数据。

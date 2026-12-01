# 第三方许可证合规审批服务

软件包交付客户前，对随包分发组件的第三方许可证进行声明管理、合规试算与清单签发。

- **API 框架**：FastAPI（交互文档 `GET /docs`，OpenAPI `GET /openapi.json`）
- **存储**：SQLite（SQLAlchemy ORM，默认数据文件 `/data/license.db`）
- **部署**：Docker Compose，数据持久化在命名卷 `license-data`

## 目录结构

```
app/
  spdx.py       受限 SPDX 表达式解析器（许可证 ID、AND、OR、括号）
  solver.py     合规试算：可行性判定、最小待申请许可集合、无解组件识别
  models.py     ORM 模型：组件、审批/禁用名单、试算、已签发清单
  schemas.py    Pydantic 请求/响应模型
  database.py   SQLite 引擎与会话
  main.py       FastAPI 应用与全部路由
tests/          pytest 单元/集成测试（34 项）
Dockerfile
docker-compose.yml
```

## 快速开始

### Docker Compose（推荐）

```bash
docker compose up --build -d
# 浏览器或 curl 访问交互文档
curl http://localhost:8000/docs
curl http://localhost:8000/health
```

SQLite 文件保存在卷 `license-data`（容器内 `/data`），容器重建后数据不丢。

### 本地运行（无 Docker 时）

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
APP_DATA_DIR=./data .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 业务规则

1. **受限 SPDX 表达式**：组件声明只接受许可证 ID、`AND`、`OR`、圆括号（连接词大小写不敏感）。
   不支持 `WITH` 异常、`+` 后缀等，非法表达式录入时返回 `400`。
2. **全包最多 12 种许可**：所有组件表达式去重后的许可证种类超过 12 种时，录入/修改返回 `400`。
3. **两份名单互斥**：同一许可证不能同时在审批名单（`approved`）和禁用名单（`denied`）中，冲突返回 `409`。
4. **合规试算** `POST /trials`：
   - 每个组件在满足声明、避开禁用许可的前提下确定选用的许可（`OR` 固定左优先，结果可复现）；
   - 待申请许可 = 实际选用但尚未批准的许可，按**种类去重且种类数最少**（按子集基数从小到大枚举，候选 ≤12 个）；
   - 未批准的许可可补申请，不阻断；只有表达式全部可选叶子都落入禁用名单时，组件才“无合规选项”，
     响应中给出组件名及卡住它们的禁用许可证。
5. **试算即快照**：试算保存当时的两份名单、全部组件声明与选许可结果；之后名单或组件变化不影响历史试算。
6. **签发校验** `POST /trials/{id}/issue`，任一不满足返回 `409` 并区分原因：
   - 试算本身存在无合规选项组件（`trial_infeasible`）；
   - 组件集合、名称或声明与试算快照不一致（`components_changed`）；
   - 原选许可未全部已批或仍被禁用（`license_status_invalid`，分别列出 `not_approved`、`denied`）。
7. **签发幂等**：同一试算重复签发只返回原清单（`returned_existing=true`），数据库唯一约束兜底并发。
8. **重启可查**：清单、试算、组件、名单均落盘 SQLite；重启后历史清单按原内容可查，重报仍返回原单。

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST/GET | `/components`，`/components/{id}`（GET/PUT/DELETE） | 组件声明 CRUD |
| GET/PUT | `/rosters/{kind}` | 查看/整体替换名单，`kind=approved|denied` |
| POST/DELETE | `/rosters/{kind}/entries[/{license_id}]` | 名单增删单条 |
| POST/GET | `/trials`，`/trials/{id}` | 创建/查看试算 |
| POST | `/trials/{id}/issue` | 凭试算签发清单（幂等） |
| GET | `/manifests`，`/manifests/{id}` | 已签发清单查询 |
| GET | `/health` | 健康检查 |

### 典型流程（curl）

```bash
# 1. 录入组件
curl -X POST localhost:8000/components -H 'Content-Type: application/json' \
  -d '{"name":"acme-log","spdx_expression":"MIT OR GPL-3.0-only"}'
curl -X POST localhost:8000/components -H 'Content-Type: application/json' \
  -d '{"name":"acme-net","spdx_expression":"Apache-2.0 AND (MIT OR ISC)"}'

# 2. 维护名单
curl -X PUT localhost:8000/rosters/denied -H 'Content-Type: application/json' \
  -d '{"license_ids":["GPL-3.0-only"]}'

# 3. 试算：得到各组件选许可与最少待申请种类
curl -X POST localhost:8000/trials

# 4. 补批后凭原试算签发（先签发会得到 409）
curl -X PUT localhost:8000/rosters/approved -H 'Content-Type: application/json' \
  -d '{"license_ids":["MIT","Apache-2.0"]}'
curl -X POST localhost:8000/trials/1/issue

# 5. 重报同一试算只返回原单
curl -X POST localhost:8000/trials/1/issue
```

## 测试

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests/ -v
```

覆盖：SPDX 解析合法/非法用例与优先级、最小待申请集合、禁用绕行与无解识别、
12 种上限、名单冲突、拒签三类原因、签发幂等、组件漂移拒签、模拟进程重启后的持久化。

# Skill 01 · 系统探索（只读）

> 对应第 1 轮。**这一轮不许改任何文件。**
> 目的：把「代码里有什么」变成「线上能用什么」。

## 为什么必须先做这一轮

不做探索直接写用例，会犯三个必然的错：

1. **只测自己看得懂的部分**（比如只挑 DRF 接口，因为好写）。
2. **把「代码存在」当成「功能可用」**（本项目 content 域就是这么翻车的）。
3. **写出一堆「接口返回 200」的用例**，因为不知道业务规则长什么样。

## 标准动作

### 步骤 1：统计规模

```bash
cd test-agent && python -m cli explore
```

产出 `test-agent/docs/route-inventory.md`。看两个数字：

- **总路由数** 和 **ViewSet 数量**。
  如果 ViewSet 只占很小比例（本项目 31/886 ≈ 3.5%），说明这个项目的「接口」
  大部分是普通 Django 视图，**按框架找接口会漏掉 96%**。

### 步骤 2：分域

按 app 统计路由数，找出主战场。本项目：

```
tools 553 / django 144 / users 34 / allauth 20 / grading 16 / testing 14 / share 8
```

553 条的 `tools` 不可能是第一目标 —— 它必然重度依赖爬虫/LLM/子进程。

### 步骤 3：实测存活状态（**最关键，别跳**）

把每个域的入口页真实打一遍，记录状态码：

```bash
for p in "/" "/health/" "/users/login/" "/content/" "/api/grading/subjects/"; do
  printf "%-28s %s\n" "$p" "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000$p)"
done
```

这一步把「代码里有什么」变成「线上能用什么」。

### 步骤 4：核对数据库与代码的一致性

**光读 models.py 会得出完全错误的结论。**

```bash
python - <<'EOF'
import sqlite3
con = sqlite3.connect('file:db.sqlite3?mode=ro', uri=True)
cur = con.cursor()
cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
names = [r[0] for r in cur.fetchall()]
print("表总数:", len(names))
for n in names: print(" ", n)
EOF
```

对照 `apps/*/models.py` 里定义的模型：
- 有模型、无表 → 该域功能已不可用（本项目 content 域，8 个模型全无表）
- 再查迁移链确认是「删了模型」还是「压根没迁移」

### 步骤 5：读权限机制

不要猜，读源码：

```
grep -rn "def .*required\|permission_classes\|@login_required" apps/
```

要弄清三件事：
- 鉴权方式：DRF 认证类？还是 session + `login_required`？
- 越权返回什么：403 还是 302 跳转？
- 角色判定依据：`is_superuser`？还是自定义 `UserRole`？

### 步骤 6：清点状态机

```
grep -rn "_CHOICES = \[" apps/*/models.py
```

有 `STATUS_CHOICES` 的地方就是状态机。重点看**有没有转移约束**（多半没有）。

## 产出格式

写进 `qa_framework/docs/01-系统探索.md`，必须包含：

| 小节 | 内容 |
| --- | --- |
| 规模事实 | 路由总数、ViewSet 数、占比 |
| 按 app 分域 | 每个 app 的路由数、模型数、**表是否存在** |
| 存活状态实测 | 路由 → 状态码，标出异常 |
| 一致性核对 | 哪些模型没有表，原因是什么 |
| 权限机制 | 读出来的事实 + 源码行号 |
| 状态机清点 | 哪些字段有状态、有无转移约束 |
| **可测性分级** | 高/低/不可测 + 理由 |

## 硬性要求

- 每个结论都要有**证据**：源码行号、curl 输出、SQL 结果。
- 不许写「推测」「应该是」。
- 测不了的要写「未验证」，不要装。

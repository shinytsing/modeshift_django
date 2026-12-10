"""测试 Agent 的命令行入口。

设计原则：Agent 不该靠「记得怎么做」，而该靠「能调用什么」。
把每一步固化成命令，Agent 只需按顺序调用，就不会漏步骤、不会各做各的。

用法：
    python -m cli doctor              # 环境自检
    python -m cli explore             # 第 1 轮：扫路由，产出清单
    python -m cli scenarios           # 第 2 轮：从清单筛出可用 UI 场景
    python -m cli gen                 # 第 2 轮：让 LLM 把场景写成 Midscene 用例
    python -m cli midscene            # 第 4 轮：Midscene 执行 YAML 用例
    python -m cli gate                # 第 4 轮：把关键断言回写成 pytest 门禁
    python -m cli api                 # 第 4 轮：跑接口用例
    python -m cli ui                  # 第 4 轮：跑 UI 用例
    python -m cli all                 # 全流程
    python -m cli status              # 看当前走到第几轮

## AI 链路

`explore → scenarios → gen → midscene → gate` 是「AI 生成用例 → AI 执行 UI → 产出报告」的完整链路。
每一环的产物都是下一环的输入，中间物都落在 `qa/generated/` 下，可人工 review 后再往下走。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT.parent
PY = PROJECT / ".venv311" / "bin" / "python"
ENVFIX = PROJECT / "qa_framework" / "tools" / "envfix"
DOCS = ROOT / "docs"
# AI 链路的中间产物与最终用例，人工可 review
GENERATED = PROJECT / "qa" / "generated"
MIDSCENE_DIR = PROJECT / "qa" / "midscene"


def _run(cmd: list[str], cwd: Path | None = None, env: dict | None = None) -> int:
    print(f"$ {' '.join(cmd)}")
    full_env = os.environ.copy()
    full_env.update(env or {})
    proc = subprocess.run(cmd, cwd=str(cwd or PROJECT), env=full_env)
    return proc.returncode


# --- doctor -----------------------------------------------------------------
def cmd_doctor(_args) -> int:
    """环境自检。任何一项 FAIL 都别急着往下走。"""
    checks: list[tuple[str, bool, str]] = []

    checks.append(("Python 解释器", PY.exists(), str(PY)))
    checks.append(("envfix 补丁", (ENVFIX / "sitecustomize.py").exists(), str(ENVFIX)))

    try:
        import playwright  # noqa: F401

        checks.append(("playwright 库", True, playwright.__file__))
    except ImportError:
        checks.append(("playwright 库", False, "未安装"))

    chrome = Path("/Applications/Google Chrome.app")
    checks.append(("系统 Chrome", chrome.exists(), str(chrome)))

    try:
        import pytest  # noqa: F401

        checks.append(("pytest", True, pytest.__version__))
    except ImportError:
        checks.append(("pytest", False, "未安装"))

    # 关键：验证 Path.mkdir 缺陷是否已被补丁修好
    probe = subprocess.run(
        [str(PY), "-c",
         "from pathlib import Path;Path('/tmp').mkdir(exist_ok=True);print('ok')"],
        capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(ENVFIX)},
    )
    checks.append(("Path.mkdir 补丁生效", probe.returncode == 0, probe.stdout.strip() or probe.stderr[-80:]))

    print("\n环境自检")
    print("-" * 62)
    failed = 0
    for name, ok, detail in checks:
        mark = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print(f"  [{mark}] {name:<22} {detail}")
    print("-" * 62)
    if failed:
        print(f"{failed} 项未通过，先修环境再往下走。")
        return 1
    print("全部通过。")
    return 0


# --- explore ----------------------------------------------------------------
_SCAN = r'''
import json, os, sys, tempfile
PROJECT = sys.argv[1]
sys.path.insert(0, os.path.join(PROJECT, "qa_framework"))
sys.path.insert(0, PROJECT)
os.chdir(tempfile.mkdtemp(prefix="agent-explore-"))
os.environ["DJANGO_SETTINGS_MODULE"] = "qafw_config.settings.test"
import django
django.setup()
from django.urls import URLPattern, URLResolver, get_resolver

rows = []
def walk(pats, prefix=""):
    for p in pats:
        if isinstance(p, URLResolver):
            walk(p.url_patterns, prefix + str(p.pattern))
        elif isinstance(p, URLPattern):
            cb = p.callback
            cls = getattr(cb, "cls", None)
            mod = (cls or cb).__module__
            rows.append({
                "path": prefix + str(p.pattern),
                "view": cls.__name__ if cls else getattr(cb, "__name__", "?"),
                "module": mod,
                "kind": "viewset" if cls and hasattr(cls, "http_method_names") else "view",
                "app": mod.split(".")[1] if mod.startswith("apps.") else mod.split(".")[0],
            })
walk(get_resolver().url_patterns)
print(json.dumps(rows, ensure_ascii=False))
'''


def cmd_explore(_args) -> int:
    """第 1 轮：只读扫描全部路由，产出清单。不改任何代码。"""
    DOCS.mkdir(parents=True, exist_ok=True)
    probe = subprocess.run(
        [str(PY), "-c", _SCAN, str(PROJECT)],
        capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": str(ENVFIX)},
    )
    if probe.returncode != 0:
        print("路由扫描失败：")
        print(probe.stderr[-2000:])
        return 1

    rows = json.loads(probe.stdout.strip().splitlines()[-1])

    from collections import Counter

    by_app = Counter(r["app"] for r in rows)
    by_kind = Counter(r["kind"] for r in rows)

    out = ["# 路由清单（自动生成，只读扫描）", ""]
    out.append(f"总路由数：**{len(rows)}**")
    out.append("")
    out.append("## 按 app 分布")
    out.append("")
    out.append("| app | 路由数 |")
    out.append("| --- | --- |")
    for app, n in by_app.most_common():
        out.append(f"| `{app}` | {n} |")
    out.append("")
    out.append("## 按类型分布")
    out.append("")
    out.append("| 类型 | 数量 |")
    out.append("| --- | --- |")
    for kind, n in by_kind.most_common():
        out.append(f"| {kind} | {n} |")
    out.append("")
    out.append("## 全量路由")
    out.append("")
    out.append("| 路径 | 视图 | 类型 | app |")
    out.append("| --- | --- | --- | --- |")
    for r in rows:
        out.append(f"| `{r['path']}` | `{r['view']}` | {r['kind']} | `{r['app']}` |")

    target = DOCS / "route-inventory.md"
    target.write_text("\n".join(out), encoding="utf-8")
    print(f"已写入 {target.relative_to(PROJECT)}（{len(rows)} 条路由）")
    print()
    print("按 app：")
    for app, n in by_app.most_common(8):
        print(f"  {app:<22} {n}")
    return 0


# --- api / ui ---------------------------------------------------------------
def cmd_scenarios(args) -> int:
    """第 2 轮（前半）：从路由清单筛出候选 UI 场景。只读，不改业务代码。"""
    from . import scenarios as sc

    inventory = DOCS / "route-inventory.md"
    if not inventory.exists():
        print(f"缺少 {inventory.relative_to(PROJECT)}，先跑 explore")
        return 1

    out_dir = GENERATED / "scenarios"
    payload = sc.build(inventory, out_dir, base=args.base_url, limit=args.limit)

    print(f"\n候选场景筛选")
    print("-" * 62)
    print(f"  源路由 {payload['total_routes']} 条 → 候选 {payload['candidate_count']} 条"
          f"（排除 {payload['rejected_count']}）")
    print(f"  产物：{(out_dir / 'candidates.json').relative_to(PROJECT)}")
    print(f"        {(out_dir / 'candidates.md').relative_to(PROJECT)}")
    print("-" * 62)
    for c in payload["candidates"][:12]:
        auth = "需登录" if c["needs_auth"] else "公开  "
        print(f"  {c['priority']}  {auth}  /{c['path']:<40} {c['view']}")
    if payload["candidate_count"] > 12:
        print(f"  ... 另有 {payload['candidate_count'] - 12} 条，见 candidates.md")
    return 0


def cmd_gen(args) -> int:
    """第 2 轮（后半）：让 LLM 把候选场景写成 Midscene 可执行的 YAML 用例。

    两种入口：
    - 默认：从 explore/scenarios 产物生成（老 AI 链路）
    - --from-requirement <id>：从 spec/requirements/<id>.md 生成到 spec/cases/
      后者的需求 id、AC 关联、来源字段是强制注入的，报告能证明用例来自哪个需求。
    """
    from . import gen as gn

    if getattr(args, "from_requirement", None):
        print(f"\n从需求生成用例：{args.from_requirement}（模型 {args.model}）")
        print("-" * 62)
        gn._load_env_file(PROJECT / ".env")
        try:
            stats = gn.generate_from_requirement(
                args.from_requirement,
                ROOT / "spec",
                model=args.model,
                base_url=args.base_url,
            )
        except (FileNotFoundError, ValueError, RuntimeError) as e:
            print(f"[FAIL] {e}")
            return 1
        print(f"  生成 {stats['cases']} 条（API {stats['api']} / UI {stats['ui']}）")
        print(f"  AC 覆盖 {stats['ac_covered']}/{stats['ac_total']}")
        print(f"  来源：{stats['source']}")
        print("-" * 62)
        print(f"  产物：{stats['out'].relative_to(PROJECT)}")
        print("  下一步：python -m cli spec（build → 执行 → 报告）")
        return 0

    cand_file = GENERATED / "scenarios" / "candidates.json"
    if not cand_file.exists():
        print("缺少 candidates.json，先跑 scenarios")
        return 1

    gn._load_env_file(PROJECT / ".env")

    payload = json.loads(cand_file.read_text(encoding="utf-8"))
    candidates = payload["candidates"]

    # --only 支持只生成指定路径，调试单个场景时不用全跑
    if args.only:
        wanted = {p.strip() for p in args.only.split(",") if p.strip()}
        candidates = [c for c in candidates if c["path"].strip("/") in wanted]
        if not candidates:
            print(f"没有匹配的候选：{args.only}")
            return 1

    if args.limit:
        candidates = candidates[: args.limit]

    out_path = GENERATED / "cases" / "generated-ui.yaml"
    rejected = GENERATED / "cases" / ".rejected.json"

    print(f"\nLLM 生成用例（模型 {args.model}）")
    print("-" * 62)
    stats = gn.generate(
        candidates, out_path, rejected,
        per_batch=args.batch, model=args.model, base_url=args.base_url,
    )
    print("-" * 62)
    print(f"  成功 {stats['cases']} 条，失败批次 {stats['failures']} 个")
    if stats["cases"]:
        print(f"  产物：{out_path.relative_to(PROJECT)}")
    if stats["failures"]:
        print(f"  失败详情：{rejected.relative_to(PROJECT)}")
        return 1
    return 0


def cmd_midscene(args) -> int:
    """第 4 轮：用 Midscene 视觉 Agent 执行 YAML 用例。

    模型通过环境变量切换，默认 Gemini（项目里已配 GEMINI_API_KEY）。
    缺凭据或额度不足时如实报错，不静默跳过。

    ## 为什么要显式设代理

    本机环境变量里的 HTTPS_PROXY 指向 59700，实测返回 502（坏代理）。
    而 7890 是通的。所以这里优先用 MIDSCENE_PROXY，没有再退回 7890，
    不要盲目继承环境里那个坏代理——否则会报成「模型不可用」，误导排查方向。
    """
    runner = MIDSCENE_DIR / "run_cases.mjs"
    if not runner.exists():
        print(f"缺少执行器：{runner.relative_to(PROJECT)}")
        return 1

    # 从 .env 取 key，转成 Midscene 认的变量名
    env = dict(os.environ)
    env_file = PROJECT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            env.setdefault(k.strip(), v.strip().strip('"').strip("'"))

    provider = args.provider or env.get("MIDSCENE_PROVIDER", "gemini")

    if provider == "gemini":
        # Gemini 走 OpenAI 兼容层：Midscene 内部用 openai SDK 发请求，
        # 所以 base_url 必须是 /v1beta/openai 这个兼容端点，而不是 /v1beta。
        env.setdefault("MIDSCENE_MODEL_BASE_URL",
                       "https://generativelanguage.googleapis.com/v1beta/openai")
        env.setdefault("MIDSCENE_MODEL_NAME", "gemini-3.5-flash-lite")
        env.setdefault("MIDSCENE_MODEL_FAMILY", "gemini")
        if not env.get("MIDSCENE_MODEL_API_KEY"):
            key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY")
            if not key:
                print("缺少模型凭据：.env 里没有 GEMINI_API_KEY")
                return 1
            env["MIDSCENE_MODEL_API_KEY"] = key
    elif provider == "deepseek":
        env.setdefault("MIDSCENE_MODEL_BASE_URL", "https://api.deepseek.com")
        env.setdefault("MIDSCENE_MODEL_NAME", "deepseek-flash")
        env.setdefault("MIDSCENE_MODEL_FAMILY", "deepseek")
        if not env.get("MIDSCENE_MODEL_API_KEY"):
            key = env.get("DEEPSEEK_API_KEY")
            if not key:
                print("缺少模型凭据：.env 里没有 DEEPSEEK_API_KEY")
                return 1
            env["MIDSCENE_MODEL_API_KEY"] = key
    else:
        # openai 兼容自定义：必须自带三个变量，不做猜测
        missing = [k for k in ("MIDSCENE_MODEL_BASE_URL", "MIDSCENE_MODEL_NAME",
                               "MIDSCENE_MODEL_FAMILY", "MIDSCENE_MODEL_API_KEY")
                   if not env.get(k)]
        if missing:
            print(f"provider={provider} 缺少变量：{', '.join(missing)}")
            return 1

    # 代理：Gemini 需要科学上网。
    # 优先用 Midscene 自己的 MIDSCENE_MODEL_HTTP_PROXY——它由 openai SDK 直接消费，
    # 比改 HTTPS_PROXY 可靠（后者对某些库不生效，且本机环境变量指向的是坏代理 59700）。
    proxy = env.get("MIDSCENE_PROXY", "http://127.0.0.1:7890")
    env["MIDSCENE_MODEL_HTTP_PROXY"] = proxy
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        env[var] = proxy
    env["NO_PROXY"] = "127.0.0.1,localhost,::1"
    env["no_proxy"] = "127.0.0.1,localhost,::1"

    env["BASE_URL"] = args.base_url

    # spec 链路用 build 生成的用例；老 chain 链路仍读 generated-ui.yaml
    case_file = getattr(args, "case_file", None)
    if case_file:
        env["AI_CASE_FILE"] = str(PROJECT / case_file)

    print(f"模型：{env['MIDSCENE_MODEL_FAMILY']}/{env['MIDSCENE_MODEL_NAME']}")
    print(f"代理：{proxy}")

    cmd = ["node", "run_cases.mjs"]
    if args.only:
        cmd += ["--only", args.only]
    if args.limit:
        cmd += ["--limit", str(args.limit)]
    return _run(cmd, cwd=MIDSCENE_DIR, env=env)


def cmd_gate(args) -> int:
    """第 4 轮：把 Midscene 结果投影成 pytest 门禁，并挂进 Allure。"""
    cmd = [str(PY), "-m", "pytest", "ai_gate", "-q", "--no-header"]
    return _run(cmd, cwd=PROJECT / "qa", env={"PYTHONPATH": str(ENVFIX)})


def _with_defaults(args, **defaults):
    """给下游子命令补上它需要、但 chain 自己没定义的参数。

    chain 只需要暴露常用开关（--limit/--only/--base-url），
    不该把所有子命令的参数都抄一遍——那样每加一个参数就要改两处。
    """
    ns = argparse.Namespace(**vars(args))
    for k, v in defaults.items():
        if getattr(ns, k, None) is None:
            setattr(ns, k, v)
    return ns


_BLOCK_PAT = ("Insufficient Balance", "insufficient_balance", "402", "Invalid API key", "Unauthorized")


def _model_blocked() -> bool:
    """检查两个阶段的产物里有没有「模型侧不可用」的痕迹。

    gen 把失败写进 .rejected.json，midscene 写进 midscene-results.json，
    两处都要看，否则哪一步先断就漏判哪一步。
    """
    probes = [
        GENERATED / "cases" / ".rejected.json",
        MIDSCENE_DIR / "results" / "midscene-results.json",
    ]
    for path in probes:
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if any(p in text for p in _BLOCK_PAT):
            return True
    return False


def cmd_chain(args) -> int:
    """AI 链路串跑：scenarios → gen → midscene → gate。

    为什么要单独一条命令：四步各自能跑，但串起来跑才知道「哪一步断了」。
    每步失败立刻停，并打印该步的产物路径，避免下一个人从头猜。

    两种失败必须分开：
      - 模型不可用（402/网络）→ 这是环境问题，不是用例失败
      - 用例真的挂了       → 这是产品问题
    混在一起会让人误以为质量变差，实际只是没额度。
    """
    stages = [
        ("1/4 scenarios", lambda: cmd_scenarios(args)),
        ("2/4 gen", lambda: cmd_gen(_with_defaults(args, model="gemini-3.5-flash-lite", batch=4))),
        ("3/4 midscene", lambda: cmd_midscene(args)),
        ("4/4 gate", lambda: cmd_gate(args)),
    ]
    for label, fn in stages:
        print(f"\n===== {label} =====")
        rc = fn()
        if rc == 0:
            print(f"[PASS] {label}")
            continue

        # 区分「环境没准备好」与「用例失败」
        if _model_blocked():
            print(f"[BLOCKED] {label}：模型额度不足，用例未真正执行")
            print("  这不是用例失败。充值或换模型后重跑：python -m cli chain")
            return 2
        print(f"[FAIL] {label} 返回 {rc}，链路在此中断")
        return rc

    print("\n链路跑通：场景 → 用例 → AI 执行 → 门禁")
    return 0


def cmd_api(args) -> int:
    """第 4 轮：跑接口用例。"""
    cmd = [str(PY), "-m", "pytest", "tests", "-q", "--no-header"]
    if args.marker:
        cmd += ["-m", args.marker]
    if args.target:
        cmd = [str(PY), "-m", "pytest", args.target, "-q", "--no-header"]
    return _run(cmd, cwd=PROJECT / "qa_framework", env={"PYTHONPATH": str(ENVFIX)})


def cmd_ui(args) -> int:
    """第 4 轮：跑 UI 用例。依赖运行中的服务。"""
    base = args.base_url
    cmd = [str(PY), "-m", "pytest", "ui", "-q", "--no-header",
           "--browser-channel=chrome"]
    if args.target:
        cmd = [str(PY), "-m", "pytest", args.target, "-q", "--no-header",
               "--browser-channel=chrome"]
    return _run(cmd, cwd=PROJECT / "qa", env={"PYTHONPATH": str(ENVFIX), "BASE_URL": base})


def cmd_build(args) -> int:
    """把 spec/cases/*.yaml 编译成可执行的 pytest 代码和 Midscene 用例。"""
    from . import build as bd

    spec_dir = ROOT / "spec"
    if not (spec_dir / "cases").exists():
        print(f"缺少用例目录：{spec_dir / 'cases'}")
        return 1

    print("\n编译 spec 用例")
    print("-" * 62)
    try:
        stats = bd.build(spec_dir, PROJECT)
    except (ValueError, FileNotFoundError) as e:
        print(f"[FAIL] {e}")
        return 1

    print(f"  读取 {len(stats['files'])} 个用例文件，共 {stats['total']} 条")
    for name, n in stats["files"].items():
        print(f"    {name:<24} {n} 条")
    print(f"  生成 API 用例 {stats['api']} 条，UI 用例 {stats['ui']} 条")
    print("-" * 62)
    for kind, path in stats["outputs"].items():
        if path:
            print(f"  {kind:<9} {path.relative_to(PROJECT)}")
    return 0


def cmd_report(args) -> int:
    """汇总需求、用例、执行结果为一张可追溯报告。"""
    from . import report as rp

    artifacts = PROJECT / "qa" / "qa" / "artifacts"
    print("\n生成追溯报告")
    print("-" * 62)
    try:
        res = rp.build_report(ROOT / "spec", artifacts, PROJECT)
    except (ValueError, FileNotFoundError) as e:
        print(f"[FAIL] {e}")
        return 1

    t, cov = res["totals"], res["coverage"]
    rate = f"{t['passed'] / t['total'] * 100:.0f}%" if t["total"] else "—"
    print(f"  用例 {t['passed']}/{t['total']} 通过（{rate}），失败 {t['failed']}，未执行 {t['not_run']}")
    print(f"  验收标准覆盖 {cov['acceptance_covered']}/{cov['acceptance_total']}")
    if res["uncovered"]:
        print(f"  [WARN] {res['uncovered']} 条验收标准没有用例覆盖，见报告「覆盖盲区」")
    print("-" * 62)
    print(f"  报告：{res['html'].relative_to(PROJECT)}")
    print(f"  摘要：{res['json'].relative_to(PROJECT)}")
    return 0


def cmd_spec(args) -> int:
    """spec 全链路：YAML 用例 → 代码 → API 执行 → UI 执行 → AI 执行 → 门禁 → 报告。

    为什么要把 API / UI / AI 三段分开跑再合并：三段失败原因完全不同
    （产品缺陷 / 页面元素缺失 / 视觉模型误判），混在一起报「有失败」没法定位。
    这里每段独立执行，最后统一汇总，报告里能看出是哪一层红的。
    """
    stages = [
        ("1/6 build", lambda: cmd_build(args)),
        ("2/6 api", lambda: _run_spec_api()),
        ("3/6 ui", lambda: _run_spec_ui(args)),
        ("4/6 midscene", lambda: cmd_midscene(_with_defaults(
            args,
            provider=None,
            only=None,
            limit=0,
            case_file="qa/midscene/generated/cases.yaml",
        ))),
        ("5/6 gate", lambda: cmd_gate(args)),
        ("6/6 report", lambda: cmd_report(args)),
    ]
    for label, fn in stages:
        print(f"\n===== {label} =====")
        rc = fn()
        # 执行阶段的失败不该中断后续——报告要能汇总全部结果
        if rc == 0:
            print(f"[PASS] {label}")
            continue
        if label.endswith(("build", "report")):
            print(f"[FAIL] {label} 返回 {rc}，链路在此中断")
            return rc
        # 只有 AI 执行阶段才可能是模型额度问题。API/UI 失败是代码或产品问题，
        # 不能因为结果目录里残留了旧的「额度不足」字样就被误判成环境问题。
        if "midscene" in label and _model_blocked():
            print(f"[BLOCKED] {label}：模型额度不足，该段未真正执行")
            continue
        print(f"[WARN] {label} 返回 {rc}（{('API 代码或产品问题' if 'api' in label else '用例/页面问题' if 'ui' in label else '执行问题')}），已记录，继续汇总")

    return _gate_exit_code()


def _gate_exit_code(summary_path: Path | None = None) -> int:
    """链路退出码由结果决定，不由「有没有跑完」决定。

    各段失败时继续往下跑是为了汇总，但最终这里要还原真实质量结论。
    独立成函数是为了能单测：不需要重跑真实 UI 和模型就能验证两种分支。
    """
    path = summary_path or (PROJECT / "qa" / "qa" / "artifacts" / "report" / "summary.json")
    try:
        gate = json.loads(path.read_text(encoding="utf-8")).get("gate") or {}
    except (OSError, json.JSONDecodeError) as e:
        print(f"\n[FAIL] 读不到门禁摘要 {path}：{e}")
        return 2

    print("\n===== 门禁判定 =====")
    if gate.get("passed"):
        print("[PASS] 全部用例通过，AC 全覆盖；cli spec 返回 0")
        return 0

    print(
        f"[FAIL] 失败 {gate.get('failed_cases', '?')} 条，未执行 {gate.get('not_run_cases', '?')} 条，"
        f"AC 盲区 {gate.get('uncovered_acceptance', '?')} 条"
    )
    failed_layers = gate.get("failed_layers") or {}
    if failed_layers:
        for cid, layers in failed_layers.items():
            print(f"  {cid}：{', '.join(layers)} 失败")
    print(f"  详见 {path}")
    return 1


def _run_spec_api() -> int:
    """跑 spec 生成的 API 用例，结果写进 Allure。

    必须显式 `-c` 指定 qa_framework/pytest.ini：从链路里启动 pytest 时，
    rootdir 会漂到项目根，读到项目根的 pytest.ini —— 那里没注册 contract
    marker，也没有 qafw_config 的 Django settings，会误报成用例失败。
    """
    cmd = [
        str(PY), "-m", "pytest", "-c", str(PROJECT / "qa_framework" / "pytest.ini"),
        "tests/generated", "-q", "--no-header",
        "--alluredir", str(PROJECT / "qa" / "qa" / "artifacts" / "allure-results"),
    ]
    return _run(
        cmd,
        cwd=PROJECT / "qa_framework",
        env={"PYTHONPATH": str(ENVFIX), "DJANGO_SETTINGS_MODULE": "qafw_config.settings.test"},
    )


def _run_spec_ui(args) -> int:
    """跑 spec 生成的 UI 用例，结果写进 Allure。"""
    base = getattr(args, "base_url", "http://127.0.0.1:8000")
    cmd = [
        str(PY), "-m", "pytest", "-c", str(PROJECT / "qa" / "pytest.ini"),
        "ui/generated", "-q", "--no-header",
        "--browser-channel=chrome",
        "--alluredir", str(PROJECT / "qa" / "qa" / "artifacts" / "allure-results"),
    ]
    return _run(
        cmd,
        cwd=PROJECT / "qa",
        env={"PYTHONPATH": str(ENVFIX), "BASE_URL": base,
             "DJANGO_SETTINGS_MODULE": "config.settings.development"},
    )


def cmd_all(args) -> int:
    """全流程：doctor → explore → api。"""
    rc = cmd_doctor(args)
    if rc:
        return rc
    rc = cmd_explore(args)
    if rc:
        return rc
    return cmd_api(args)


# --- status -----------------------------------------------------------------
ROUNDS = [
    ("第 0 轮 立规矩", ROOT / "AGENTS.md"),
    ("第 1 轮 系统探索", PROJECT / "qa_framework" / "docs" / "01-系统探索.md"),
    ("第 2 轮 业务梳理", PROJECT / "qa_framework" / "docs" / "02-业务梳理.md"),
    ("第 3 轮 用例设计", PROJECT / "qa_framework" / "docs" / "03-用例设计.md"),
    ("第 4 轮 执行与缺陷", PROJECT / "qa_framework" / "docs" / "04-执行与缺陷.md"),
]


def cmd_status(_args) -> int:
    """看当前走到第几轮，哪一轮的产物还缺。"""
    print("\n六轮进度")
    print("-" * 62)
    for label, path in ROUNDS:
        mark = "OK  " if path.exists() else "MISS"
        size = f"{path.stat().st_size // 1024}KB" if path.exists() else "-"
        rel = path.relative_to(PROJECT)
        print(f"  [{mark}] {label:<18} {size:>5}  {rel}")
    print("-" * 62)
    missing = [lbl for lbl, p in ROUNDS if not p.exists()]
    if missing:
        print("缺产物：" + "、".join(missing))
        return 1
    print("六轮产物齐全。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="test-agent", description="测试 Agent CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="环境自检").set_defaults(func=cmd_doctor)
    sub.add_parser("explore", help="第 1 轮：扫路由").set_defaults(func=cmd_explore)
    sub.add_parser("status", help="六轮进度").set_defaults(func=cmd_status)

    p_sc = sub.add_parser("scenarios", help="第 2 轮：从清单筛候选 UI 场景")
    p_sc.add_argument("--base-url", default="http://127.0.0.1:8000")
    p_sc.add_argument("--limit", type=int, default=40, help="最多输出多少条候选")
    p_sc.set_defaults(func=cmd_scenarios)

    p_gen = sub.add_parser("gen", help="第 2 轮：LLM 把场景写成 Midscene 用例")
    p_gen.add_argument("--model", default="gemini-3.5-flash-lite")
    p_gen.add_argument("--batch", type=int, default=4, help="每批生成多少条")
    p_gen.add_argument("--limit", type=int, default=8, help="本轮最多生成多少条")
    p_gen.add_argument("--only", default=None, help="只生成指定路径，逗号分隔")
    p_gen.add_argument("--base-url", default="http://127.0.0.1:8000",
                       help="抓真实页面内容用的地址")
    p_gen.add_argument("--from-requirement", default=None, metavar="REQ_ID",
                       help="从 spec/requirements/<REQ_ID>.md 生成用例到 spec/cases/")
    p_gen.set_defaults(func=cmd_gen)

    p_ms = sub.add_parser("midscene", help="第 4 轮：Midscene 执行 YAML 用例")
    p_ms.add_argument("--base-url", default="http://127.0.0.1:8000")
    p_ms.add_argument("--provider", default=None,
                      choices=["gemini", "deepseek", "custom"],
                      help="模型提供方，默认读 MIDSCENE_PROVIDER 或 gemini")
    p_ms.add_argument("--only", default=None, help="只跑指定 id，逗号分隔")
    p_ms.add_argument("--limit", type=int, default=0)
    p_ms.add_argument("--case-file", default=None,
                      help="指定用例文件（相对项目根），默认走旧链路的 generated-ui.yaml")
    p_ms.set_defaults(func=cmd_midscene)

    sub.add_parser("gate", help="第 4 轮：AI 结果转 pytest 门禁").set_defaults(func=cmd_gate)

    sub.add_parser("build", help="spec：YAML 用例编译成 pytest 代码").set_defaults(func=cmd_build)
    sub.add_parser("report", help="spec：汇总需求→用例→结果为追溯报告").set_defaults(func=cmd_report)

    p_spec = sub.add_parser("spec", help="spec 全链路：build→api→ui→midscene→gate→report")
    p_spec.add_argument("--base-url", default="http://127.0.0.1:8000")
    p_spec.set_defaults(func=cmd_spec)

    p_chain = sub.add_parser("chain", help="AI 链路串跑：scenarios→gen→midscene→gate")
    p_chain.add_argument("--base-url", default="http://127.0.0.1:8000")
    p_chain.add_argument("--limit", type=int, default=6, help="本轮最多生成/执行多少条")
    p_chain.add_argument("--only", default=None, help="只跑指定 id 或路径，逗号分隔")
    p_chain.set_defaults(func=cmd_chain)

    p_api = sub.add_parser("api", help="跑接口用例")
    p_api.add_argument("--marker", "-m", default=None, help="pytest marker，如 smoke")
    p_api.add_argument("--target", "-t", default=None, help="指定文件或目录")
    p_api.set_defaults(func=cmd_api)

    p_ui = sub.add_parser("ui", help="跑 UI 用例")
    p_ui.add_argument("--base-url", default="http://127.0.0.1:8000")
    p_ui.add_argument("--target", "-t", default=None)
    p_ui.set_defaults(func=cmd_ui)

    p_all = sub.add_parser("all", help="全流程")
    p_all.add_argument("--marker", "-m", default=None)
    p_all.add_argument("--target", "-t", default=None)
    p_all.set_defaults(func=cmd_all)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

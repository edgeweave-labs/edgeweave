"""bin/weave vibe …：vibe agent 在工作台的對話裡用的幾個指令。

  check    重跑這個小專案、從每個螢幕讀回畫面存成 PNG、列出被拒絕的畫面和錯誤（工作台每一輪結束也用同一份程式獨立驗一次）
  designs  交出 2–3 個設計稿（設計確認），這一輪就停下來等使用者選
  choice   需求有歧義時，給使用者幾個可以直接點的選項
  needs    平台還不支援這個需求：寫成待辦，停下來說明
  title    給這個小專案一個顯示名稱（中文白話）

工作台啟動 agent 時用環境變數指定：WEAVE_HUB_FILE（這個小專案自己的模擬場）、WEAVE_VIBE_APP（小專案名）、
WEAVE_VIBE_OUT（它的 out 資料夾）、WEAVE_VIBE_REPLY（這一輪要交給工作台的回覆檔）。
"""
import argparse
import asyncio
import json
import os
from pathlib import Path

import plugins
from cli import hubfile
from cli.lang import T
from cli.report import Report, die

ROOT = Path(__file__).resolve().parent.parent
WORK = Path(os.environ.get("EW_VIBE_ROOT") or plugins.workspace_dir())       # 工作區（小專案各自的 git repo 在這裡），不是平台 repo


def add_parser(sub, common):
    p = sub.add_parser("vibe", help=T("cli.vibe.h00"))
    vs = p.add_subparsers(dest="vibe_cmd", required=True)
    vs.add_parser = lambda *a, **k: argparse._SubParsersAction.add_parser(vs, *a, parents=[common], **k)
    c = vs.add_parser("check", help=T("cli.vibe.h01"))
    c.add_argument("--app", default=None, help=T("cli.vibe.h02"))
    c.add_argument("--no-restart", action="store_true", help=T("cli.vibe.h03"))
    c.add_argument("--timeout", type=float, default=10.0)
    d = vs.add_parser("designs", help=T("cli.vibe.h04"))
    d.add_argument("--option", nargs=3, action="append", required=True, metavar=(T("cli.vibe.h05"), T("cli.vibe.h06"), T("cli.vibe.h07")))
    d.add_argument("--question", default="選一個設計，或直接說想怎麼改")      # a stored default shown in the chat (not help text): left as is
    ch = vs.add_parser("choice", help=T("cli.vibe.h09"))
    ch.add_argument("question")
    ch.add_argument("--option", action="append", required=True, metavar=T("cli.vibe.h10"))
    n = vs.add_parser("needs", help=T("cli.vibe.h11"))
    n.add_argument("what", help=T("cli.vibe.h12"))
    n.add_argument("--why", default="", help=T("cli.vibe.h13"))
    s = vs.add_parser("status", help=T("cli.vibe.h14"))
    s.add_argument("--app", default=None, help=T("cli.vibe.h02"))
    t = vs.add_parser("title", help=T("cli.vibe.h16"))
    t.add_argument("name")
    return p


def _env(a):
    app = getattr(a, "app", None) or os.environ.get("WEAVE_VIBE_APP")
    return app, os.environ.get("WEAVE_VIBE_OUT"), os.environ.get("WEAVE_VIBE_REPLY")


def _reply_update(path, key, value, append=False):
    p = Path(path)
    data = {}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            data = {}
    if append:
        data.setdefault(key, []).append(value)
    else:
        data[key] = value
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def cmd_status(a, app):
    from vibe import status as status_mod
    if not app:
        return die("要指定小專案：--app 名稱（在工作台裡會自動帶）", a.json, 2)
    try:
        d = status_mod.info(WORK, app)
    except ValueError as e:
        return die(str(e), a.json, 1)
    rep = Report("vibe-status", a.json)
    for line in status_mod.lines(d):
        rep.say(line)
    rep.data.update(d)
    return rep.finish()


def run(a):
    cmd = a.vibe_cmd
    app, out, reply = _env(a)
    if cmd == "check":
        return cmd_check(a, app, out)
    if cmd == "status":
        return cmd_status(a, app)
    if not reply:
        return die("這個指令只能在工作台的 vibe 對話裡用（沒有 WEAVE_VIBE_REPLY）", a.json, 2)
    rep = Report("vibe-" + cmd, a.json)
    if cmd == "designs":
        opts = []
        for title, desc, images in a.option:
            imgs = [i for i in images.split(",") if i]
            for i in imgs:
                if not (WORK / i).is_file() and not Path(i).is_file():
                    return die("設計圖 %s 不存在：先用 bin/weave mock … -o out/vibe/<名稱>/xxx.png 畫出來" % i, a.json, 2)
            opts.append({"title": title, "desc": desc, "images": imgs})
        if not 1 <= len(opts) <= 4:
            return die("設計稿一次交 2–3 個（最多 4 個）", a.json, 2)
        _reply_update(reply, "designs", {"question": a.question, "options": opts})
        rep.say("已交出 %d 個設計稿，工作台會顯示給使用者選。這一輪到這裡就停，不要繼續寫程式。" % len(opts))
    elif cmd == "choice":
        _reply_update(reply, "choice", {"question": a.question, "options": a.option})
        rep.say("已把問題交給使用者（%d 個選項）。這一輪到這裡就停，等他選。" % len(a.option))
    elif cmd == "needs":
        _reply_update(reply, "needs", {"what": a.what, "why": a.why}, append=True)
        rep.say("已記成平台待辦：「%s」。這個需求不要自己去改平台；用一兩句白話跟使用者說明做不到的原因就結束。" % a.what)
    elif cmd == "title":
        _reply_update(reply, "title", a.name)
        rep.say("顯示名稱：%s" % a.name)
    return rep.finish()


def cmd_check(a, app, out):
    from vibe import check
    if not app:
        return die("要指定小專案：--app 名稱（在工作台裡會自動帶）", a.json, 2)
    out_dir = Path(out) if out else WORK / "out" / "vibe" / app
    try:
        info = hubfile.read(a.hub_file)
    except hubfile.NoHub as e:
        return die(str(e), a.json, 1)
    rep = Report("vibe-check", a.json)
    try:
        res = asyncio.run(check.run_check(info, app, out_dir / "shots", restart=not a.no_restart, timeout=a.timeout,
                                          app_dir=WORK / app))
    except check.CheckError as e:
        return die(str(e), a.json, 1)
    for line in check.lines(res):
        rep.say(line)
    rep.ok = res["ok"]
    rep.data.update(res)
    return rep.finish()

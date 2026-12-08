#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新增多仓源自动同步（GitHub Actions 定时运行）。

逐源从上游拉取最新配置 json 与相对依赖资源（js/json/ext/jar）回写仓库：
  - 拉取/解析失败：保留本地上次快照，不删不改，记录跳过；
  - 单个资源下载失败：保留本地已有文件，不覆盖；
  - spider 远程 jar 下载到本地并按实际 md5 改写为相对路径；下载失败保留远程地址；
  - 配置成功解析后才覆盖本地配置文件。

脚本本身不 commit/push，由对应 workflow 统一提交推送。
用法: python3 scripts/sync_new_sources.py
"""
import hashlib
import json
import os
import re
import ssl
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = {"User-Agent": "Mozilla/5.0 (doubao-sync)"}
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

# 每条:
#   name       源名（日志用）
#   config     仓库内配置相对路径
#   upstream   上游配置 URL
#   asset_base 相对资源(./...)基址，无本地资源为 None
#   local_jar  spider 落地后的本地 jar 文件名，保留远程 spider 为 None
SOURCES = [
    {
        "name": "心魔",
        "config": "xinmo/yw.json",
        "upstream": "https://gh-proxy.com/raw.githubusercontent.com/yw88075/tvbox/main/yw.json",
        "asset_base": "https://gh-proxy.com/raw.githubusercontent.com/yw88075/tvbox/main/",
        "local_jar": "HeChengChaXiu.jar",
    },
    {
        "name": "健康家用",
        "config": "jiankang/tvbox1.json",
        "upstream": "https://gitlab.com/noimank/tvbox/-/raw/main/tvbox1.json",
        "asset_base": "https://gh-proxy.com/raw.githubusercontent.com/CandyMuj/ResourceInterface/main/TVBox/",
        "local_jar": "candymuj.jar",
    },
    {
        "name": "小盒子",
        "config": "xiaohezi/xhz.json",
        "upstream": "http://xhztv.top/xhz",
        "asset_base": "http://xhztv.top/xhz/",
        "local_jar": "Yoursmile.jar",
    },
    {
        "name": "夏夏影视",
        "config": "xiaxia/qk4k.json",
        "upstream": "https://11405.kstore.space/xiaye/qk4k.json",
        "asset_base": "https://11405.kstore.space/xiaye/",
        "local_jar": None,
    },
    {
        "name": "创享影视",
        "config": "chuangxiang/cx.json",
        "upstream": "https://ys.cxkjg.cn/api/provide/tvbox",
        "asset_base": None,
        "local_jar": None,
    },
]


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        return r.read()


def strip_comments(text):
    """剥离 // 与 /* */ 注释，保留字符串内部内容。"""
    out, i, n = [], 0, len(text)
    in_str, str_ch = False, ""
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1]); i += 2; continue
            if c == str_ch:
                in_str = False
            i += 1; continue
        if c in "\"'":
            out.append(c)
            in_str, str_ch = True, c; i += 1; continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2; continue
        out.append(c); i += 1
    return "".join(out)


def parse(text):
    return json.loads(strip_comments(text))


def rel_refs(data):
    """提取站点级 ./ 开头的 ext/jar 相对路径集合。"""
    refs = set()
    for s in data.get("sites", []) or []:
        if not isinstance(s, dict):
            continue
        for fld in ("ext", "jar"):
            v = s.get(fld)
            if isinstance(v, str) and v.startswith("./"):
                refs.add(v[2:].split(";")[0])
    return refs


def dl_asset(base, rel, dst):
    """下载相对资源；成功覆盖，失败保留本地旧文件。返回是否更新。"""
    if not base:
        return False
    url = base + urllib.parse.quote(rel)
    try:
        data = fetch(url, timeout=30)
        if not data:
            return False
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        open(dst, "wb").write(data)
        return True
    except Exception as e:
        print(f"    [资源失败] {rel}: {type(e).__name__}: {e}")
        return False


def sync_source(src):
    name, cfg = src["name"], src["config"]
    cfg_path = os.path.join(ROOT, cfg)
    print(f"\n=== 同步【{name}】{cfg} ===")

    # 1. 拉上游配置
    try:
        text = fetch(src["upstream"], timeout=30).decode("utf-8-sig", errors="replace")
        data = parse(text)
        print(f"    上游拉取成功: {len(data.get('sites') or [])} 站")
    except Exception as e:
        print(f"    [跳过] 上游不可用，保留本地快照: {type(e).__name__}: {e}")
        return False

    # 2. 下载相对依赖资源（失败保留本地）
    base_dir = os.path.dirname(cfg_path)
    for rel in sorted(rel_refs(data)):
        dst = os.path.join(base_dir, rel)
        if os.path.exists(dst) and os.path.getsize(dst) > 0:
            continue  # 本地已有，补缺为主
        dl_asset(src["asset_base"], rel, dst)

    # 3. spider jar 本地化（远程 jar 下载到本地，按实际 md5 改写）
    spider = data.get("spider", "") or ""
    if src["local_jar"] and spider.startswith("http"):
        jar_url = spider.split(";")[0]
        jar_path = os.path.join(base_dir, src["local_jar"])
        try:
            jar = fetch(jar_url, timeout=60)
            if jar:
                open(jar_path, "wb").write(jar)
                md5 = hashlib.md5(jar).hexdigest()
                text = re.sub(r'"spider"\s*:\s*"[^"]*"',
                              f'"spider":"./{src["local_jar"]};md5;{md5}"',
                              text, count=1)
                print(f"    spider jar 本地化: {src['local_jar']} ({len(jar)} B, md5 {md5[:8]})")
        except Exception as e:
            print(f"    [jar失败] 保留远程 spider: {type(e).__name__}: {e}")

    # 4. 回写本地配置（解析通过才覆盖）
    os.makedirs(base_dir, exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(text.rstrip() + "\n")
    print(f"    已写回 {cfg}")
    return True


def main():
    print("====== 新增多仓源自动同步 ======")
    ok, skip = [], []
    for src in SOURCES:
        (ok if sync_source(src) else skip).append(src["name"])
    print("\n====== 汇总 ======")
    print(f"成功: {', '.join(ok) or '无'}")
    print(f"保留快照(跳过): {', '.join(skip) or '无'}")
    # 脚本不因个别源失败整体报错；workflow 提交步骤按是否有变更处理


if __name__ == "__main__":
    main()

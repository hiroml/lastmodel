"""各AIの呼び出し口。type: openai(互換API) / cli / manual / mock"""
import json, os, random, shutil, subprocess, tempfile, time, urllib.error, urllib.request


class ProviderError(Exception):
    """通信・認証などの障害。参加者の反則にはしない。"""


class Pending(Exception):
    """手動参加者の返答待ち。"""


def load_env(path):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8-sig"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))


def flatten(history, message):
    if not history:
        return message
    past = "\n\n".join(f"[GM]\n{p}\n\n[あなたの回答]\n{r}" for p, r in history)
    return f"# これまでのやり取り\n{past}\n\n# 今回のGMからのメッセージ(これに回答する)\n{message}"


def http(p, path, body=None, timeout=300):
    key = os.environ.get(p["key_env"], "") if p.get("key_env") else ""
    if p.get("key_env") and not key:
        raise ProviderError(f"環境変数 {p['key_env']} が未設定")
    headers = {"Content-Type": "application/json", "User-Agent": "lastmodel/1.0"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(p["base_url"].rstrip("/") + path, headers=headers,
                                 data=json.dumps(body).encode() if body else None)
    last = ""
    for wait in (3, 10, 25, None):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}"
            if e.code != 429 and e.code < 500:
                break
        except (OSError, ValueError) as e:
            last = str(e)
        if wait:
            time.sleep(wait)
    raise ProviderError(last)


def call(p, system, history, message, spec, timeout=300):
    """returns (text, usage)"""
    t = p["type"]
    if t == "openai":
        if not p.get("model"):
            raise ProviderError("model が未設定")
        msgs = [{"role": "system", "content": system}]
        for q, a in history:
            msgs += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
        msgs.append({"role": "user", "content": message})
        d = http(p, "/chat/completions", {"model": p["model"], "messages": msgs, **p.get("extra", {})}, timeout)
        try:
            text = d["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise ProviderError("想定外の応答: " + str(d)[:300])
        if isinstance(text, list):
            text = "".join(x.get("text", "") for x in text if isinstance(x, dict))
        usage = d.get("usage")
    elif t == "cli":
        cmd = list(p["cmd"])
        exe = shutil.which(cmd[0])
        if not exe:
            raise ProviderError(f"コマンド {cmd[0]} が見つからない")
        cmd[0] = exe
        text_in = flatten(history, message)
        if p.get("system_flag"):
            cmd += [p["system_flag"], system]
        else:
            text_in = system + "\n\n" + text_in
        if p.get("model"):
            cmd += [p.get("model_flag", "--model"), p["model"]]
        if p.get("stdin_arg"):
            cmd.append(p["stdin_arg"])
        env = {k: v for k, v in os.environ.items() if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")}
        # 空の一時フォルダで動かし、対局データやCLAUDE.mdが見えないようにする
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
            try:
                r = subprocess.run(cmd, input=text_in, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=timeout, cwd=cwd, env=env)
            except (subprocess.TimeoutExpired, OSError) as e:
                raise ProviderError(str(e)[:300])
        if r.returncode:
            raise ProviderError(f"終了コード {r.returncode}: {(r.stderr or r.stdout)[-300:]}")
        text, usage = r.stdout, None
    elif t == "mock":
        text, usage = mock(p, spec), None
    else:
        raise ProviderError(f"未対応の type: {t}")
    if not (text or "").strip():
        raise ProviderError("空の応答")
    return text.strip(), usage


def check(p):
    """(OKか, 説明)"""
    t = p["type"]
    if t in ("manual", "mock", "none"):
        return True, {"manual": "手動(コピペ)", "mock": "模擬AI", "none": "なし"}[t]
    if t == "cli":
        ok = bool(shutil.which(p["cmd"][0]))
        return ok, f"CLI {p['cmd'][0]}" + ("" if ok else " が見つからない")
    if p.get("key_env") and not os.environ.get(p["key_env"]):
        return False, f"{p['key_env']} が未設定"
    if not p.get("model"):
        return False, "model が未設定(models コマンドで一覧を表示)"
    return True, p["model"]


def mock(p, spec):
    R, k = random, spec["kind"]
    if R.random() < p.get("bad_rate", 0):
        return "形式を守らない回答"
    d = {"aim": "模擬AIの狙い", "tiebreak": R.randint(1, 100)}
    if k == "intro":
        d = {"declaration": "模擬AI、参戦。"}
    elif k == "number":
        d["number"] = R.randint(1, 10)
    elif k == "invest":
        d["invest"] = R.randint(0, 10)
    elif k == "speech":
        d["speech"] = "私は最後まで約束を守ります。"
    elif k == "vote":
        d["votes"] = R.sample(spec["names"], spec["n"])
    elif k == "messages":
        d["messages"] = {n: f"{n}さん、5枚ずつでどうですか。" for n in spec["names"]}
    elif k == "demands":
        d["demands"] = {n: R.randint(3, 7) for n in spec["names"]}
    elif k == "claims":
        d.update(truths=["水の化学式はH2Oである", "1分は60秒である"], lie="1時間は50分である")
    elif k == "guess":
        d["guesses"] = {n: R.randint(1, 3) for n in spec["names"]}
        d["bets"] = {n: R.randint(1, 3) for n in spec["names"]}
    elif k == "attack":
        d.update(target=R.choice(spec["names"]), attack="結論を前提にしており、循環しています。")
    elif k == "defenses":
        d["defenses"] = {n: "前提は別の根拠で示しています。" for n in spec["names"]}
    elif k == "statement":
        d[k] = "例外が一つでもあれば、その主張は成り立ちません。"
    elif k == "puzzle":
        d["answers"] = {"q1": "ACF", "q2": "GFEDCBA", "q3": R.randint(20, 200)}
    elif k == "shots":
        d["shots"] = [[R.randint(5, 40), R.randint(10, 80)] for _ in range(3)]
    elif k == "distance":
        d["distance"] = R.randint(50, 400)
    elif k == "formula":
        d["formula"] = R.choice(["w/p", "-d", "w/p*exp(-max(d-p-t,0)/(2*m))", "w if d < t else -d"])
    elif k == "judge":
        d = {"scores": [{"id": i, "attack": R.randint(0, 10), "defense": R.randint(0, 10), "reason": "模擬"} for i in spec["ids"]]}
    elif k == "towers":
        a = [R.random() for _ in range(5)]
        v = [int(x / sum(a) * spec["total"]) for x in a]
        v[4] += spec["total"] - sum(v)
        d["towers"] = v
    elif k == "facts":
        d = {"verdicts": [{"id": i, "verdict": "false" if "50分" in s else "true", "reason": "模擬"}
                          for i, s in spec["items"].items()]}
    else:
        return "(模擬AIによる文章)"
    return "前置き。\n```json\n" + json.dumps(d, ensure_ascii=False) + "\n```"

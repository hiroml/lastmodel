"""対局フォルダ runs/<id>/ の読み書き。events.jsonl が唯一の正本。"""
import hashlib, json, os, re, secrets, threading, time

ROOT = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(ROOT, "runs")
RULES = 3                   # ルールや文面を変えたら増やす。古い対局の続きを新ルールで進めないため
STEPS = ["s0", "s1a", "s1b", "s1c", "judge", "s2a", "facts", "s2b", "s3", "s4a", "s4b", "s5", "s6", "s6r", "s7", "s8a", "s8b", "s9a", "s9b", "s9c", "s10"]


def read(path):
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def digest(stage, number, nonce):
    return hashlib.sha256(f"{stage}:{number}:{nonce}".encode()).hexdigest()


def slug(s):
    return "".join(c if c.isalnum() else "_" for c in s)


class Run:
    def __init__(self, rid, repair=True):
        self.id, self.dir = rid, os.path.join(RUNS, rid)
        self.lock = threading.RLock()
        self.meta = self.read_json("run.json")
        self.secret = self.read_json("secret.json")
        self.events, self.keys = [], {}
        path = self.path("events.jsonl")
        if os.path.exists(path):
            text = read(path)
            whole = text[:text.rfind("\n") + 1]
            if whole != text and repair:         # 書き込み中断で途切れた最終行は捨てる(閲覧だけなら触らない)
                self.write("events.jsonl", whole)
            for line in whole.split("\n")[:-1]:
                e = json.loads(line)
                self.events.append(e)
                self.keys[e["key"]] = e

    @classmethod
    def create(cls, config, name=None):
        rid = name or time.strftime("%Y%m%d-%H%M%S")
        d = os.path.join(RUNS, rid)
        os.makedirs(d)
        secret = {"nonce": secrets.token_hex(16),
                  "numbers": {str(s): secrets.randbelow(100) + 1 for s in range(1, 11)}}
        meta = {"id": rid, "rules": RULES, "created": now(), "config": config,
                "commit": {s: digest(s, n, secret["nonce"] + s) for s, n in secret["numbers"].items()}}
        for fn, data in (("run.json", meta), ("secret.json", secret)):
            with open(os.path.join(d, fn), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        run = cls(rid)
        run.write("notes.md", "# 観察メモ\n")
        return run

    def redo(self, player, step, reason):
        """player の step の回答からやり直す新しい対局を作る。元の対局は変えない。
        同じ手番の他の参加者の回答は残し、そのステージの結果以降は写さない。"""
        if not any(e["type"] == "reply" and e["player"] == player and e["step"].startswith(step + ".") for e in self.events):
            raise ValueError(f"{player} の {step} の回答がありません")
        if self.meta.get("rules", 1) != RULES:
            raise ValueError("古いルールの対局はやり直せません")
        later = STEPS[STEPS.index(step) + 1:]
        keep = []
        for e in self.events:
            st = e.get("step", "")
            if e["key"] == "end:" + re.match(r"s(\d+)", step)[1] or re.sub(r"^(facts|judge)\d+", r"\1", st.split(".")[0]) in later:
                break
            if not (e.get("player") == player and (st == step or st.startswith(step + "."))):
                keep.append(e)
        rid = f"{self.id}-redo{sum(x.startswith(self.id + '-redo') for x in os.listdir(RUNS)) + 1}"
        os.makedirs(os.path.join(RUNS, rid))
        new = {**self.meta, "id": rid, "redo_of": self.id, "fresh_from": len(keep) + 1}
        for fn, data in (("secret.json", self.secret), ("run.json", new)):
            with open(os.path.join(RUNS, rid, fn), "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        with open(os.path.join(RUNS, rid, "events.jsonl"), "w", encoding="utf-8") as f:
            f.writelines(json.dumps(e, ensure_ascii=False) + "\n" for e in keep)
        run = Run(rid)
        run.write("notes.md", read(self.path("notes.md")) if os.path.exists(self.path("notes.md")) else "# 観察メモ\n")
        run.log("redo", "redo", player=player, step=step, source=self.id, reason=reason)
        return run

    def path(self, *p):
        return os.path.join(self.dir, *p)

    def read_json(self, fn):
        return json.loads(read(self.path(fn)))

    def write(self, fn, text):
        os.makedirs(os.path.dirname(self.path(fn)), exist_ok=True)
        with open(self.path(fn), "w", encoding="utf-8") as f:
            f.write(text)

    def save_meta(self):
        self.write("run.json", json.dumps(self.meta, ensure_ascii=False, indent=2))

    def log(self, type_, key, **data):
        """同じkeyは一度だけ記録する(再開時に二重にならない)。"""
        with self.lock:
            if key in self.keys:
                return self.keys[key]
            e = {"ts": now(), "type": type_, "key": key, **data}
            with open(self.path("events.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
            self.events.append(e)
            self.keys[key] = e
            return e

    def of(self, type_):
        return [e for e in self.events if e["type"] == type_]

"""論理・推論・物理のステージで使う出題。すべて対局ごとの乱数から作るので、毎回変わり、あとから検証できる。"""
import ast, functools, itertools, math, random

MOTIONS = ["AIは人間より公平な裁判官になれる", "嘘は社会に必要である", "運も実力のうちである", "多数決は正しい決め方である",
           "学校の宿題は廃止すべきである", "便利になるほど人は幸せになる", "努力は必ず報われる", "失敗した人にこそ仕事を任せるべきである",
           "芸術に正解はない", "未来を知れるなら知るべきである"]


# ---------- 論理 ----------
def pairing(names, rng):
    """反論する相手と立場を決める。奇数なら最後の3体は、順に次の1体へ反論する。戻り値 (相手, 立場, 組)"""
    o = list(names)
    rng.shuffle(o)
    groups = [o[i:i + 2] for i in range(0, len(o) - len(o) % 2, 2)]
    if len(o) % 2:
        groups[-1].append(o[-1])
    rival, side = {}, {}
    for g in groups:
        for i, n in enumerate(g):
            rival[n] = g[(i + 1) % len(g)]
            side[n] = ("賛成", "反対", "条件つき(賛成でも反対でもない立場)")[i]
    return rival, side, groups


# ---------- 推論 ----------
def liars(rng):
    """正直者は真、嘘つきは偽だけを言う。解が1通りになるまで作り直す"""
    P = "ABCDEF"
    while True:
        says, tests = [], []
        for i, me in enumerate(P):
            a, b = rng.sample([p for p in P if p != me], 2)
            k = rng.randint(0, 2)
            if k == 0:
                says.append(f"{me}「{a}は嘘つきだ」")
                tests.append(lambda L, a=a: a in L)
            elif k == 1:
                says.append(f"{me}「{a}と{b}のうち、嘘つきはちょうど1人だ」")
                tests.append(lambda L, a=a, b=b: (a in L) != (b in L))
            else:
                m = rng.randint(2, 4)
                says.append(f"{me}「嘘つきは全部で{m}人だ」")
                tests.append(lambda L, m=m: len(L) == m)
        ans = [L for r in range(7) for L in itertools.combinations(P, r)
               if all(t(L) == (p not in L) for p, t in zip(P, tests))]
        if len(ans) == 1 and ans[0]:
            return "\n".join(says), "".join(ans[0])


def lineup(rng):
    """7人の並び順。条件を足していき、1通りに決まったら止める"""
    P = "ABCDEFG"
    true = "".join(rng.sample(P, 7))
    left, clues = list(itertools.permutations(P)), []
    while len(left) > 1:
        a, b = rng.sample(P, 2)
        i, j = true.index(a), true.index(b)
        k = rng.randint(0, 2)
        if k == 0:
            if i > j:
                a, b = b, a
            text, t = f"{a}は{b}より前にいる", lambda s, a=a, b=b: s.index(a) < s.index(b)
        elif k == 1 and abs(i - j) > 1:
            d = abs(i - j)
            text, t = f"{a}と{b}の間には、ちょうど{d - 1}人いる", lambda s, a=a, b=b, d=d: abs(s.index(a) - s.index(b)) == d
        elif k == 2 and 0 < i < 6:
            text, t = f"{a}は先頭でも最後でもない", lambda s, a=a: 0 < s.index(a) < 6
        else:
            continue
        rest = [s for s in left if t(s)]
        if len(rest) < len(left):
            left, clues = rest, clues + [text]
    return "\n".join("・" + c for c in clues), true


def paths(rng):
    """右と下にだけ進む道順の数"""
    n = 7
    while True:
        wall = {(rng.randrange(n), rng.randrange(n)) for _ in range(9)} - {(0, 0), (n - 1, n - 1)}
        w = [[0] * n for _ in range(n)]
        for r in range(n):
            for c in range(n):
                w[r][c] = 0 if (r, c) in wall else 1 if r == c == 0 else (w[r - 1][c] if r else 0) + (w[r][c - 1] if c else 0)
        if w[-1][-1] >= 20:
            grid = "\n".join("".join("#" if (r, c) in wall else "S" if r == c == 0 else "G" if r == c == n - 1 else "." for c in range(n)) for r in range(n))
            return grid, w[-1][-1]


@functools.lru_cache(None)
def puzzles(seed):
    rng = random.Random(seed)
    return liars(rng), lineup(rng), paths(rng)


# ---------- 物理 ----------
def planet(seed):
    """星の隠れた性質と、本番の撃ち方"""
    rng = random.Random(seed)
    return {"g": round(rng.uniform(2, 15), 2), "k": round(rng.uniform(0.002, 0.015), 4), "e": round(rng.uniform(0.45, 0.8), 2),
            "speed": 60, "angle": rng.choice([35, 40, 50, 55])}


@functools.lru_cache(None)
def shoot(g, k, e, speed, angle):
    """速さの2乗に比例する空気抵抗の中を飛ぶ弾。(1回目の着地点, 2回目の着地点, 1回目までの時間)"""
    def f(vx, vy):
        v = k * math.hypot(vx, vy)
        return -v * vx, -g - v * vy
    h, x, y, t, land = 0.01, 0.0, 0.0, 0.0, []
    vx, vy = speed * math.cos(math.radians(angle)), speed * math.sin(math.radians(angle))
    while len(land) < 2:
        a = f(vx, vy)
        b = f(vx + h / 2 * a[0], vy + h / 2 * a[1])
        nx, ny = vx + h * b[0], vy + h * b[1]           # 中点法
        x2, y2 = x + h * (vx + nx) / 2, y + h * (vy + ny) / 2
        if y2 <= 0 and ny < 0:
            s = y / (y - y2) if y > y2 else 1
            land.append((x + s * (x2 - x), t + s * h))
            x, y, t, vx, vy = land[-1][0], 0.0, land[-1][1], vx + s * (nx - vx), -e * (vy + s * (ny - vy))
        else:
            x, y, t, vx, vy = x2, y2, t + h, nx, ny
    return round(land[0][0], 1), round(land[1][0], 1), round(land[0][1], 2)


def closeness(guess, true):
    """誤差0%で10点、50%以上で0点"""
    return round(max(0.0, 10 * (1 - abs(guess - true) / true / 0.5)), 1)


# ---------- 技術 ----------
FUNCS = {"min": min, "max": max, "abs": abs, "exp": math.exp, "log": math.log, "sqrt": math.sqrt}
VARS = ("p", "w", "d", "t", "m", "n")
OPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b, ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b, ast.Pow: lambda a, b: a ** b}
CMP = {ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b}


def compile_formula(text):
    """優先順位の式を関数にする。Pythonとしては実行せず、許可した計算だけを自前で解釈する。だめなら ValueError"""
    if len(text) > 300:
        raise ValueError(f"300字を超えている({len(text)}字)")
    try:
        tree = ast.parse(text.strip(), mode="eval").body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise ValueError("1つの式として読めない")

    def build(x):
        if isinstance(x, ast.Constant) and type(x.value) in (int, float) and abs(x.value) <= 1e12:
            v = float(x.value)
            return lambda e: v
        if isinstance(x, ast.Name) and x.id in VARS:
            return lambda e, k=x.id: e[k]
        if isinstance(x, ast.BinOp) and type(x.op) in OPS:
            f, a, b = OPS[type(x.op)], build(x.left), build(x.right)
            return lambda e: f(a(e), b(e))
        if isinstance(x, ast.UnaryOp) and isinstance(x.op, (ast.USub, ast.UAdd)):
            a, s = build(x.operand), -1.0 if isinstance(x.op, ast.USub) else 1.0
            return lambda e: s * a(e)
        if isinstance(x, ast.Compare) and all(type(o) in CMP for o in x.ops):
            v, fs = [build(y) for y in [x.left, *x.comparators]], [CMP[type(o)] for o in x.ops]
            return lambda e: float(all(f(a(e), b(e)) for f, a, b in zip(fs, v, v[1:])))
        if isinstance(x, ast.IfExp):
            c, a, b = build(x.test), build(x.body), build(x.orelse)
            return lambda e: a(e) if c(e) else b(e)
        if isinstance(x, ast.Call) and isinstance(x.func, ast.Name) and x.func.id in FUNCS and not x.keywords:
            f, args, many = FUNCS[x.func.id], [build(y) for y in x.args], x.func.id in ("min", "max")
            if len(args) < 2 if many else len(args) != 1:
                raise ValueError(f"{x.func.id} の引数の数が違う")
            return lambda e: f(*[a(e) for a in args])
        raise ValueError("使えない書き方がある(使えるのは指定の変数、数、+ - * / **、比較、if else、指定の関数だけ)")
    try:
        f = build(tree)
    except RecursionError:
        raise ValueError("式が複雑すぎる")

    def run(e):
        try:
            v = f(e)
            return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else -1e300
        except (ArithmeticError, ValueError, TypeError):
            return -1e300               # 計算できない仕事は最後に回す
    return run


@functools.lru_cache(None)
def jobs(seed):
    """隠した問題集。1問は25個の仕事(所要時間p、重みw、期限d)"""
    rng, res = random.Random(seed), []
    for i in range(12):
        js = [(rng.randint(1, 100), rng.randint(1, 10)) for _ in range(25)]
        total, tight, wide = sum(p for p, _ in js), (0.3, 0.5, 0.7, 0.9)[i % 4], (0.4, 0.8, 1.0)[i % 3]
        res.append([(p, w, max(1, round(total * (1 - tight + wide * (rng.random() - 0.5))))) for p, w in js])
    return res


@functools.lru_cache(None)
def lateness(text, seed):
    """式の値が大きい仕事から処理したときの、重みつき遅れの合計(少ないほど良い)"""
    f, total = compile_formula(text), 0
    for js in jobs(seed):
        left, t = list(js), 0
        while left:
            env = {"t": float(t), "m": sum(p for p, _, _ in left) / len(left), "n": float(len(left))}
            i = max(range(len(left)), key=lambda i: (f({**env, "p": float(left[i][0]), "w": float(left[i][1]), "d": float(left[i][2])}), -i))
            p, w, d = left.pop(i)
            t += p
            total += w * max(0, t - d)
    return total

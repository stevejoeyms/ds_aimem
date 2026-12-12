import collections
import datetime
import hmac
import re
import secrets

LABELS = {
    "phone": r"手机(?:号码?)?|移动电话|mobile|phone(?:_?number)?|电话",
    "id": r"身份证(?:件)?(?:号码?)?|证件号|id_card|national_id",
    "email": r"电子邮件|邮箱(?:地址)?|e-?mail",
    "card": r"银行卡(?:号码?)?|卡号|银行账号|账户|credit_card|card_number",
    "landline": r"座机|固定电话|固话|landline",
    "passport": r"护照(?:号码?)?|passport",
    "permit": r"台胞证|回乡证|(?:港澳|台湾)?通行证(?:号码?)?|permit",
    "plate": r"车牌(?:号码?)?|号牌|license_plate|plate",
}
BUSINESS = re.compile(
    r"(订单(?:号码?)?|会员号|条码|物流单号|运单号|工单号|统一社会信用代码|SKU|零件号|order_?id|tracking_?id|VIN)\s*[:=]?\s*$",
    re.IGNORECASE,
)
FIELD = re.compile("|".join(f"(?P<{k}>{v})" for k, v in LABELS.items()), re.IGNORECASE)
SEP = r"[ \-]*"
PREFIX = r"(?:(?:\+|00?)?86|\(\+?86\))"
MOBILE = rf"(?:{PREFIX}{SEP}(?:\(0\){SEP})?)?1[3-9]\d{SEP}\d{{4}}{SEP}\d{{4}}"
AREA = rf"(?:{PREFIX}{SEP}\(?0?[1-9]\d{{1,2}}\)?|\(?0[1-9]\d{{1,2}}\)?)"
EXT = r"(?: *(?:转|分机|#|ext\.?|x|-) *\d{1,6})?"
PATTERNS = {
    "email": r"(?:(?<=<!--)|(?<![a-z0-9._%+-])(?!--))[a-z0-9._%+-]+(?:@|%40)(?:[a-z0-9\u3400-\u9fff-]+\.)+(?:xn--[a-z0-9-]+|[a-z]{2,63}|[\u3400-\u9fff]{2,10})(?!--(?!>)|[a-z0-9]|-(?!->))",
    "phone": MOBILE,
    "id": rf"\d{{6}}{SEP}(?:\d{{8}}{SEP}\d{{3}}{SEP}[\dx]|\d{{6}}{SEP}\d{{3}})",
    "landline": rf"{AREA}{SEP}\d{{3,4}}{SEP}\d{{4}}{EXT}",
    "passport": rf"(?:[ge]{SEP}\d|e[a-hj-np-z]){SEP}(?:\d{SEP}){{6}}\d",
    "mrz": r"(?:[ge]\d|e[a-hj-np-z])\d{7}(?=\dchn)",
    "permit": rf"(?:[clthm]{SEP}\d|c[a-hj-np-z]){SEP}(?:\d{SEP}){{6}}\d(?:\d{{2}})?",
    "plate": r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼使领][ ·-]*[a-z](?:[ ·-]*[a-z0-9]){4,5}[ ·-]*[a-z0-9挂学警港澳领使]",
    "card": rf"[1-9](?:{SEP}\d){{13,18}}",
}
RULES = [
    (
        kind,
        re.compile(
            pattern
            if kind in ("email", "mrz")
            else rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])",
            re.IGNORECASE,
        ),
    )
    for kind, pattern in PATTERNS.items()
]
TAG = re.compile(r"\[(?:[a-z]+_[0-9a-f]{24}|redacted)\]")
SPACE = str.maketrans(
    {
        **{i: i - 0xFEE0 for i in range(0xFF01, 0xFF5F)},
        **{ord(c): 32 for c in "\u00a0\u3000\u202f\u2009"},
        **{ord(c): 45 for c in "‐‑–—−"},
    }
)
INVISIBLE = frozenset("\u200b\u200c\u200d\u2060\ufeff")


def normalized(text):
    if INVISIBLE.isdisjoint(text):
        return text.translate(SPACE), range(len(text))
    chars, offsets = [], []
    for i, ch in enumerate(text):
        if ch not in INVISIBLE:
            chars.append(ch)
            offsets.append(i)
    return "".join(chars).translate(SPACE), offsets


def valid_id(value):
    try:
        if len(value) == 15:
            datetime.date(1900 + int(value[6:8]), int(value[8:10]), int(value[10:12]))
            return True
        datetime.date(int(value[6:10]), int(value[10:12]), int(value[12:14]))
        weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
        return (
            "10X98765432"[sum(int(n) * w for n, w in zip(value, weights)) % 11]
            == value[-1]
        )
    except ValueError:
        return False


def luhn(value):
    total = 0
    for i, ch in enumerate(reversed(value)):
        n = int(ch) * (1 + i % 2)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def field_type(name):
    match = FIELD.fullmatch(name.strip())
    return match.lastgroup if match else None


def canonical(kind, value):
    if kind == "email":
        return value.replace("%40", "@")
    key = re.sub(r"[ ().·+\-]", "", value).upper()
    if kind == "permit" and len(key) == 11:
        return key[:9]
    return key[-11:] if kind == "phone" else key


class Scope:
    def __init__(self):
        self._key = secrets.token_bytes(32)
        self.counts = collections.Counter()
        self.uncertain = collections.Counter()
        self.scope_id = secrets.token_hex(12)

    def close(self):
        self._key = None

    def _token(self, kind, key):
        digest = hmac.digest(self._key, (kind + "\0" + key).encode(), "sha256").hex()[
            :24
        ]
        self.counts[kind] += 1
        return f"[{kind}_{digest}]"

    def metadata(self):
        return {
            "scope": self.scope_id,
            "counts": dict(self.counts),
            "uncertain": dict(self.uncertain),
            "comparison": "仅同一范围同类型完整代号可比较原字段，不能据此认定同一客户。局部遮罩不可比较。",
        }

    def column(self, field, values):
        kind = field_type(field)
        masked = []
        comparable = []
        for value in values:
            raw = "" if value is None else str(value)
            token = self.mask(raw, field=field)
            masked.append(token)
            comparable.append(
                bool(
                    kind
                    and token != raw
                    and not isinstance(value, float)
                    and TAG.fullmatch(token)
                    and token.startswith("[" + kind + "_")
                )
            )
        return masked, {
            "scope": self.scope_id,
            "represents": kind or "unknown",
            "method": "scoped-token",
            "comparable": comparable,
            "comparison": self.metadata()["comparison"],
        }

    def mask(self, text, *, field=""):
        if self._key is None:
            raise RuntimeError("作用域已关闭")
        if not text.strip() or TAG.fullmatch(text):
            return text
        column = field_type(field)
        if column:
            text = text.strip()
            if TAG.fullmatch(text):
                return text
        line, offsets = normalized(text)
        matches = []
        for kind, pattern in RULES:
            for match in pattern.finditer(line):
                start, end = match.span()
                before = line[max(0, start - 32) : start]
                business = BUSINESS.search(field) or BUSINESS.search(before)
                actual = "passport" if kind == "mrz" else kind
                key = canonical(actual, match[0])
                if kind == "id" and not valid_id(key):
                    if not re.search(r"(身份证|证件号)", before):
                        continue
                    self.uncertain["id"] += 1
                    matches.append((start, end, "redacted", ""))
                    continue
                if kind == "card" and not (
                    luhn(key)
                    or key.startswith(
                        ("34", "37", "4", "5", "62", "65", "35", "36", "30")
                    )
                ):
                    continue
                if business and not column:
                    if kind not in ("phone", "email", "id"):
                        continue
                    kind_for_token = "business"
                else:
                    kind_for_token = actual
                matches.append((start, end, kind_for_token, key))
                if kind == "landline":
                    while extra := SHARED_AREA.match(line, end):
                        matches.append((*extra.span(1), "redacted", ""))
                        self.uncertain["landline"] += 1
                        end = extra.end()
        if column:
            exact = [
                m for m in matches if m[0] == 0 and m[1] == len(line) and m[2] == column
            ]
            if exact:
                return self._token(column, exact[0][3])
        # 明确字段即使格式有误也保护，残缺/掩码不生成可关联标识。
        if column:
            if not any(
                a == 0
                and b == len(line)
                and (k == column or (column == "phone" and k == "landline"))
                for a, b, k, _ in matches
            ):
                self.uncertain[column] += 1
                self.counts[column] += 1
                return "[redacted]"
        elif not matches:
            return self._labels(text)
        out, cursor = [], 0
        for start, end, kind, key in sorted(matches, key=lambda m: (m[0], -m[1])):
            left, right = offsets[start], offsets[end - 1] + 1
            if left >= cursor:
                out.extend(
                    (
                        text[cursor:left],
                        "[redacted]" if kind == "redacted" else self._token(kind, key),
                    )
                )
            elif right > cursor:
                out.append("[redacted]")
                self.uncertain[kind] += 1
            cursor = max(cursor, right)
        return self._labels("".join(out) + text[cursor:])

    def _labels(self, text):
        def replace(m):
            kind = field_type(m[1])
            if not kind:
                return m[0]
            return m[1] + m[2] + self.mask(m[3], field=m[1])

        return INLINE.sub(replace, text)


SHARED_AREA = re.compile(r"[、/,，] *(\d{7,8})(?!\d|元|件|单)")
INLINE = re.compile(
    "(" + "|".join(LABELS.values()) + r")([ \t]*[:：=][ \t]*| +)"
    r"([\u3400-\u9fff\w.-]+[@＠][\w.-]+|"
    r"[+＋]?\d{2,6}(?:[ -]\d{1,8}){1,5}[xXＸ]?|"
    r"[a-z0-9０-９*＠@._+\-]{4,})",
    re.IGNORECASE,
)

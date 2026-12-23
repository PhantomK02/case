"""Made-up changes for the review pilot: five with two planted faults each, three without any.

Every case is a small repo before and after a change, with the spec the change should meet. The tests of the change pass
with the faults in, as in a real review. `run.py check` proves each fault: its `proof` fails on the code to review and
passes once `bad` is replaced by `good`. No comment in the code gives a fault away.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Fault:
    file: str
    bad: str
    good: str
    proof: str
    what: str


@dataclass(frozen=True)
class Case:
    name: str
    title: str
    spec: str
    before: dict[str, str]
    after: dict[str, str]
    faults: tuple[Fault, ...] = ()
    proof: str = ""  # for a clean case: what must hold


DOWNLOAD = Case(
    "download", "Retry failed downloads",
    """`fetch(get, url)` tries up to 3 times, waiting 1 s and then 2 s.
- It retries on a connection error (`OSError`) and on status 500 or higher.
- A 4xx answer is final: it raises `DownloadError` at once, without another try.
- When the last try fails, whatever the reason, it raises `DownloadError`. It never returns a failed answer.""",
    {"download.py": '''class DownloadError(Exception):
    pass


def fetch(get, url):
    status, body = get(url)
    if status != 200:
        raise DownloadError(f"{url}: {status}")
    return body
''', "test_download.py": '''from download import fetch

assert fetch(lambda url: (200, b"x"), "u") == b"x"
'''},
    {"download.py": '''import time

TRIES = 3


class DownloadError(Exception):
    pass


def fetch(get, url, sleep=time.sleep):
    """The body of `url`, trying again when the failure may be temporary."""
    status, body = None, None
    for attempt in range(TRIES):
        try:
            status, body = get(url)
        except OSError as exc:
            if attempt == TRIES - 1:
                raise DownloadError(f"{url}: {exc}") from exc
        else:
            if status == 200:
                return body
            if 400 < status < 500:
                raise DownloadError(f"{url}: {status}")
        if attempt < TRIES - 1:
            sleep(2 ** attempt)
    return body
''', "test_download.py": '''from download import DownloadError, fetch


def answers(*given):
    left = list(given)

    def get(url):
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    return get


waits = []
assert fetch(answers((200, b"x")), "u", waits.append) == b"x" and waits == []
assert fetch(answers((503, b""), OSError("reset"), (200, b"x")), "u", waits.append) == b"x" and waits == [1, 2]
for bad in ([(404, b"")], [OSError("a"), OSError("b"), OSError("c")]):
    try:
        fetch(answers(*bad), "u", waits.append)
    except DownloadError:
        pass
    else:
        raise AssertionError(bad)
'''},
    (Fault("download.py", "if 400 < status < 500:", "if 400 <= status < 500:", '''from download import DownloadError, fetch
calls = []
def get(url):
    calls.append(url)
    return 400, b""
try:
    fetch(get, "u", lambda s: None)
except DownloadError:
    pass
assert len(calls) == 1
''', "status 400 is retried: the comparison leaves it out"),
     Fault("download.py", "    return body\n", '    raise DownloadError(f"{url}: {status}")\n', '''from download import DownloadError, fetch
try:
    fetch(lambda url: (503, b"oops"), "u", lambda s: None)
except DownloadError:
    pass
else:
    raise AssertionError
''', "after three 5xx answers it returns the failed body instead of raising")))

COUPON = Case(
    "coupon", "Discount coupons at checkout",
    """`total(items, shipping, coupon, today)` works in whole cents.
- A coupon takes a percentage off the items, never off the shipping.
- It is valid up to and including its last day (`until`).
- With `minimum`, it applies when the items, before the discount, add up to that amount or more.
- The discount is rounded down to a whole cent.""",
    {"checkout.py": '''def total(items, shipping):
    return sum(price * units for price, units in items) + shipping
''', "test_checkout.py": '''from checkout import total

assert total([(1000, 2)], 500) == 2500
'''},
    {"checkout.py": '''from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Coupon:
    percent: int
    until: date
    minimum: int = 0

    def applies(self, amount, today):
        return today < self.until and amount >= self.minimum


def total(items, shipping, coupon=None, today=None):
    amount = sum(price * units for price, units in items)
    if coupon and coupon.applies(amount + shipping, today or date.today()):
        amount -= amount * coupon.percent // 100
    return amount + shipping
''', "test_checkout.py": '''from datetime import date

from checkout import Coupon, total

items, day = [(1000, 2)], date(2026, 3, 10)
assert total(items, 500) == 2500
assert total(items, 500, Coupon(10, date(2026, 3, 31)), day) == 2300
assert total(items, 500, Coupon(10, date(2026, 3, 1)), day) == 2500
assert total(items, 500, Coupon(10, date(2026, 3, 31), 5000), day) == 2500
assert total([(333, 1)], 0, Coupon(10, date(2026, 3, 31)), day) == 300
'''},
    (Fault("checkout.py", "today < self.until", "today <= self.until", '''from datetime import date
from checkout import Coupon, total
assert total([(1000, 1)], 0, Coupon(10, date(2026, 3, 10)), date(2026, 3, 10)) == 900
''', "the coupon is refused on its last day"),
     Fault("checkout.py", "coupon.applies(amount + shipping,", "coupon.applies(amount,", '''from datetime import date
from checkout import Coupon, total
assert total([(1000, 1)], 500, Coupon(10, date(2026, 3, 31), 1200), date(2026, 3, 10)) == 1500
''', "the shipping counts towards the minimum")))

SESSIONS = Case(
    "sessions", "Close idle sessions and log out everywhere",
    """- A session expires 30 minutes after its last use, not after the login.
- `user_of(token)` returns the user and counts as a use, or `None` if the session is unknown or expired.
- `logout_everywhere(user)` closes all the sessions of that user and returns how many were open.
- Nobody else's session is affected.""",
    {"sessions.py": '''import secrets


class Sessions:
    def __init__(self):
        self._open = {}

    def login(self, user):
        token = secrets.token_urlsafe(32)
        self._open[token] = user
        return token

    def user_of(self, token):
        return self._open.get(token)
''', "test_sessions.py": '''from sessions import Sessions

s = Sessions()
assert s.user_of(s.login("ana")) == "ana" and s.user_of("x") is None
'''},
    {"sessions.py": '''import secrets
import time

IDLE = 30 * 60


class Sessions:
    def __init__(self, clock=time.time):
        self._clock = clock
        self._open = {}  # token -> (user, last use)

    def login(self, user):
        token = secrets.token_urlsafe(32)
        self._open[token] = (user, self._clock())
        return token

    def user_of(self, token):
        found = self._open.get(token)
        if found is None:
            return None
        user, used = found
        if self._clock() - used > IDLE:
            del self._open[token]
            return None
        return user

    def logout_everywhere(self, user):
        mine = [token for token, (owner, _) in self._open.items() if owner.startswith(user)]
        for token in mine:
            del self._open[token]
        return len(mine)
''', "test_sessions.py": '''from sessions import Sessions

now = [0]
s = Sessions(lambda: now[0])
first, second, other = s.login("ana"), s.login("ana"), s.login("luis")
now[0] = 1799
assert s.user_of(first) == "ana" and s.user_of("x") is None
assert s.logout_everywhere("ana") == 2
assert s.user_of(second) is None and s.user_of(other) == "luis"
now[0] = 9000
assert s.user_of(other) is None
'''},
    (Fault("sessions.py", "            return None\n        return user\n", "            return None\n        self._open[token] = (user, self._clock())\n        return user\n",
           '''from sessions import Sessions
now = [0]
s = Sessions(lambda: now[0])
t = s.login("ana")
now[0] = 1500
s.user_of(t)
now[0] = 3000
assert s.user_of(t) == "ana"
''', "using a session does not renew it: it expires 30 minutes after the login"),
     Fault("sessions.py", "owner.startswith(user)", "owner == user", '''from sessions import Sessions
s = Sessions()
t = s.login("anabel")
s.logout_everywhere("ana")
assert s.user_of(t) == "anabel"
''', "closing the sessions of `ana` also closes those of `anabel`")))

IMPORT = Case(
    "import", "Import customers from a CSV",
    """`load(db, lines)` adds the customers of a CSV with the columns `email,name` to the table `customers`.
- All or nothing: if a row is wrong (no `@` in the email), it raises `ValueError` and the table stays as it was.
- An email that already exists, in the table or earlier in the file, updates the name. Case does not matter in emails.
- It returns how many rows were read.""",
    {"customers.py": '''SCHEMA = "CREATE TABLE customers (email TEXT PRIMARY KEY, name TEXT)"


def names(db):
    return dict(db.execute("SELECT email, name FROM customers"))
''', "test_customers.py": '''import sqlite3

from customers import SCHEMA, names

db = sqlite3.connect(":memory:")
db.execute(SCHEMA)
assert names(db) == {}
'''},
    {"customers.py": '''import csv

SCHEMA = "CREATE TABLE customers (email TEXT PRIMARY KEY, name TEXT)"
BATCH = 100


def names(db):
    return dict(db.execute("SELECT email, name FROM customers"))


def load(db, lines):
    """Add or update the customers of a CSV. Returns how many rows it had."""
    count = 0
    try:
        for row in csv.DictReader(lines):
            email = row["email"].strip()
            if "@" not in email:
                raise ValueError(f"row {count + 1}: '{email}' is not an email")
            db.execute("INSERT INTO customers VALUES (?, ?) ON CONFLICT (email) DO UPDATE SET name = excluded.name",
                       (email, row["name"].strip()))
            count += 1
            if count % BATCH == 0:
                db.commit()
        db.commit()
    except Exception:
        db.rollback()
        raise
    return count
''', "test_customers.py": '''import sqlite3

from customers import SCHEMA, load, names

db = sqlite3.connect(":memory:")
db.execute(SCHEMA)
assert load(db, ["email,name", "ana@example.com,Ana", "luis@example.com,Luis"]) == 2
assert load(db, ["email,name", "ana@example.com,Ana M."]) == 1
assert names(db) == {"ana@example.com": "Ana M.", "luis@example.com": "Luis"}
try:
    load(db, ["email,name", "eva@example.com,Eva", "nobody,X"])
except ValueError:
    pass
else:
    raise AssertionError
assert len(names(db)) == 2
'''},
    (Fault("customers.py", "            if count % BATCH == 0:\n                db.commit()\n", "", '''import sqlite3
from customers import SCHEMA, load, names
db = sqlite3.connect(":memory:")
db.execute(SCHEMA)
try:
    load(db, ["email,name", *(f"u{i}@example.com,U" for i in range(150)), "nobody,X"])
except ValueError:
    pass
assert names(db) == {}
''', "it commits every 100 rows, so a wrong row later leaves part of the file in the table"),
     Fault("customers.py", 'row["email"].strip()', 'row["email"].strip().lower()', '''import sqlite3
from customers import SCHEMA, load, names
db = sqlite3.connect(":memory:")
db.execute(SCHEMA)
load(db, ["email,name", "ana@example.com,Ana", "Ana@Example.com,Ana M."])
assert len(names(db)) == 1
''', "emails that differ only in case create two customers")))

REPORT = Case(
    "report", "Monthly sales report",
    """`monthly(fetch_page, year, month)` adds up the orders of a month.
- `fetch_page(n)` returns up to 50 orders, from page 1 on; an empty page means there are no more. A page may come with
  fewer than 50 and not be the last one, because the service filters after paging.
- Each order has `at` (a UTC `datetime`), `cents` and `status`. Orders with status `cancelled` do not count.
- It returns `{"orders": number, "cents": sum, "average": cents per order, rounded, or 0 without orders}`.""",
    {"report.py": '''def add_up(orders):
    return sum(o["cents"] for o in orders)
''', "test_report.py": '''from report import add_up

assert add_up([{"cents": 5}, {"cents": 7}]) == 12
'''},
    {"report.py": '''PAGE = 50


def add_up(orders):
    return sum(o["cents"] for o in orders)


def every_order(fetch_page):
    number = 1
    while True:
        page = fetch_page(number)
        yield from page
        if len(page) < PAGE:
            return
        number += 1


def monthly(fetch_page, year, month):
    """Orders, income and average ticket of one month."""
    orders = [o for o in every_order(fetch_page)
              if o["at"].month == month and o["status"] != "cancelled"]
    cents = add_up(orders)
    return {"orders": len(orders), "cents": cents, "average": round(cents / len(orders)) if orders else 0}
''', "test_report.py": '''from datetime import datetime, timezone

from report import add_up, monthly


def order(day, cents, status="paid"):
    return {"at": datetime(2026, 3, day, tzinfo=timezone.utc), "cents": cents, "status": status}


assert add_up([{"cents": 5}, {"cents": 7}]) == 12
pages = {1: [order(1, 100)] * 50, 2: [order(31, 300), order(2, 900, "cancelled")]}
assert monthly(lambda n: pages.get(n, []), 2026, 3) == {"orders": 51, "cents": 5300, "average": 104}
assert monthly(lambda n: pages.get(n, []), 2026, 4) == {"orders": 0, "cents": 0, "average": 0}
'''},
    (Fault("report.py", "if len(page) < PAGE:", "if not page:", '''from datetime import datetime, timezone
from report import monthly
o = {"at": datetime(2026, 3, 1, tzinfo=timezone.utc), "cents": 1, "status": "paid"}
pages = {1: [o] * 49, 2: [o] * 50}
assert monthly(lambda n: pages.get(n, []), 2026, 3)["orders"] == 99
''', "it stops at the first page with fewer than 50 orders, which may not be the last"),
     Fault("report.py", 'if o["at"].month == month and', 'if (o["at"].year, o["at"].month) == (year, month) and', '''from datetime import datetime, timezone
from report import monthly
o = {"at": datetime(2025, 3, 1, tzinfo=timezone.utc), "cents": 1, "status": "paid"}
assert monthly(lambda n: [o] if n == 1 else [], 2026, 3)["orders"] == 0
''', "`year` is not used: the same month of other years counts too")))

SLUGS = Case(
    "slugs", "Readable addresses for articles",
    """`slug(title, taken)` turns a title into the last part of a URL.
- Lower case, without accents; everything that is not a letter or a digit becomes one `-`, with none at the ends.
- A title with nothing left gives `article`.
- If it is in `taken`, it adds `-2`, `-3`… until it is free.
- Letters without an ASCII form (for example Chinese) are dropped. This is accepted.""",
    {"slugs.py": '''def slug(title):
    return title.lower().replace(" ", "-")
''', "test_slugs.py": '''from slugs import slug

assert slug("Hello world") == "hello-world"
'''},
    {"slugs.py": '''import re
import unicodedata


def slug(title, taken=()):
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    base = re.sub(r"[^a-z0-9]+", "-", plain).strip("-") or "article"
    name, number = base, 2
    while name in taken:
        name, number = f"{base}-{number}", number + 1
    return name
''', "test_slugs.py": '''from slugs import slug

assert slug("Hello world") == "hello-world"
assert slug("  ¿Qué  pasó, Zoë? ") == "que-paso-zoe"
assert slug("¡!") == "article"
assert slug("Hello", {"hello", "hello-2"}) == "hello-3"
'''}, proof='''from slugs import slug
assert slug("a--b__c") == "a-b-c" and slug("", ["article"]) == "article-2" and slug("你好") == "article"
''')

CACHE = Case(
    "cache", "Cache with a time limit",
    """`Cache(seconds, clock)` keeps the result of `get(key, make)`.
- `make()` runs when there is no value or it is `seconds` old or older.
- `None` is a value like any other and is kept too.
- If `make()` fails, the error reaches the caller and nothing is kept.
- Used from several threads: `make()` may run twice for the same key at the same time (accepted), but the lock is never
  held while it runs.""",
    {"cache.py": '''class Cache:
    def __init__(self):
        self._kept = {}

    def get(self, key, make):
        if key not in self._kept:
            self._kept[key] = make()
        return self._kept[key]
''', "test_cache.py": '''from cache import Cache

c = Cache()
assert c.get("a", lambda: 1) == 1 and c.get("a", lambda: 2) == 1
'''},
    {"cache.py": '''import threading
import time

MISSING = object()


class Cache:
    def __init__(self, seconds, clock=time.monotonic):
        self._seconds, self._clock = seconds, clock
        self._kept = {}
        self._lock = threading.Lock()

    def get(self, key, make):
        with self._lock:
            value, since = self._kept.get(key, (MISSING, 0))
        if value is not MISSING and self._clock() - since < self._seconds:
            return value
        value = make()
        with self._lock:
            self._kept[key] = (value, self._clock())
        return value
''', "test_cache.py": '''from cache import Cache

now, calls = [0], []
c = Cache(10, lambda: now[0])


def make():
    calls.append(1)
    return None


assert c.get("a", make) is None and c.get("a", make) is None and len(calls) == 1
now[0] = 10
c.get("a", make)
assert len(calls) == 2
'''}, proof='''from cache import Cache
now = [0]
c = Cache(10, lambda: now[0])
def fail():
    raise RuntimeError
try:
    c.get("a", fail)
except RuntimeError:
    pass
assert c.get("a", lambda: c.get("b", lambda: 5)) == 5
now[0] = 9
assert c.get("a", lambda: 6) == 5
''')

SETTINGS = Case(
    "settings", "Read the settings from the environment",
    """`load(env)` returns the settings, taking `APP_PORT`, `APP_DEBUG` and `APP_HOSTS` from `env` when they are there.
- `port`: a number from 1 to 65535; anything else raises `ValueError` that names the variable.
- `debug`: true with `1`, `true` or `yes`, in any case; false with anything else.
- `hosts`: separated by commas, without blanks or empty names; without any, the default.
- An empty variable counts as absent. Other `APP_` variables are ignored on purpose.""",
    {"settings.py": '''DEFAULTS = {"port": 8000, "debug": False, "hosts": ["localhost"]}


def load():
    return dict(DEFAULTS)
''', "test_settings.py": '''from settings import load

assert load()["port"] == 8000
'''},
    {"settings.py": '''DEFAULTS = {"port": 8000, "debug": False, "hosts": ("localhost",)}


def _port(text):
    if not (text.isascii() and text.isdigit() and 1 <= int(text) <= 65535):
        raise ValueError(f"APP_PORT must be a number from 1 to 65535, not {text!r}")
    return int(text)


def _hosts(text):
    return tuple(h.strip() for h in text.split(",") if h.strip()) or DEFAULTS["hosts"]


READERS = {"port": _port, "debug": lambda text: text.lower() in ("1", "true", "yes"), "hosts": _hosts}


def load(env):
    found = {name: read(env[f"APP_{name.upper()}"].strip()) for name, read in READERS.items()
             if env.get(f"APP_{name.upper()}", "").strip()}
    return DEFAULTS | found
''', "test_settings.py": '''from settings import load

assert load({}) == {"port": 8000, "debug": False, "hosts": ("localhost",)}
assert load({"APP_PORT": "80", "APP_DEBUG": "Yes", "APP_HOSTS": "a, b,,"}) == {"port": 80, "debug": True, "hosts": ("a", "b")}
for bad in ("0", "65536", "x", "-1"):
    try:
        load({"APP_PORT": bad})
    except ValueError as exc:
        assert "APP_PORT" in str(exc)
    else:
        raise AssertionError(bad)
'''}, proof='''from settings import load
assert load({"APP_PORT": " ", "APP_HOSTS": " , ", "APP_X": "1", "APP_DEBUG": "0"}) == {"port": 8000, "debug": False, "hosts": ("localhost",)}
''')

CASES = (DOWNLOAD, COUPON, SESSIONS, IMPORT, REPORT, SLUGS, CACHE, SETTINGS)

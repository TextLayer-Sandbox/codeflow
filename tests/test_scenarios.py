"""End-to-end tests: run golden scenarios of a small fixture repo through the pytest plugin."""

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from codeflows import Codeflow, CodeflowError, CodeGraph, golden_scenario

PYPROJECT = """
[project]
name = "shop"
version = "0.1.0"

[tool.pytest.ini_options]
pythonpath = ["src", "vendor"]
testpaths = ["tests"]
"""

PRICING = '''
def tax(amount):
    return round(amount * 0.2, 2)


def total(amount):
    return amount + tax(amount)
'''

INVOICE = '''
import functools
import json

from shop.pricing import total


class Invoice:
    def __init__(self, items):
        self.items = items

    def amount(self):
        return sum(price_of(item) for item in self.items)

    def render(self):
        return json.dumps({"amount": self.amount()})


def price_of(item):
    return total(item["price"])


def by_price(item):
    return item["price"]


def combine(left, right):
    return left + right


def cheapest_first(items):
    return sorted(items, key=by_price)


def sum_prices(items):
    return functools.reduce(combine, [item["price"] for item in items])


def doubled(values):
    double = lambda value: value * 2
    return [double(value) for value in values]


def prices(items):
    for item in items:
        yield item["price"]


def listed_prices(items):
    return list(prices(items))


class Receipt:
    def __init__(self):
        self.label = "receipt"

    def __repr__(self):
        return describe()


def describe():
    return "receipt"
'''

CATALOG = '''
import collections
from dataclasses import dataclass


@dataclass
class Item:
    name: str
    price: float


Point = collections.namedtuple("Point", ["x", "y"])

exec("def shout(text):\\n    return text.upper() + '!'", globals())
'''

SCENARIOS = '''
from codeflows import golden_scenario
from shop.catalog import Item, Point, shout
from shop.invoice import Invoice, Receipt, cheapest_first, doubled, listed_prices, sum_prices

ITEMS = [{"price": 10}, {"price": 20}]


@golden_scenario("customer pays invoice")
def test_customer_pays_invoice():
    invoice = Invoice(ITEMS)
    assert invoice.amount() == 36.0
    assert invoice.render() == '{"amount": 36.0}'
    assert cheapest_first(ITEMS) == ITEMS
    assert sum_prices(ITEMS) == 30
    assert doubled([1, 2, 3]) == [2, 4, 6]
    assert listed_prices(ITEMS) == [10, 20]


@golden_scenario("customer browses catalog")
def test_customer_browses_catalog():
    assert Item("pen", 2.5).price == 2.5
    assert Point(1, 2).y == 2
    assert shout("hi") == "HI!"


@golden_scenario("customer cancels order")
def test_customer_cancels_order():
    Invoice([]).amount()
    raise RuntimeError("cancelled")


@golden_scenario("customer disputes receipt")
def test_customer_disputes_receipt():
    assert Receipt() == 999


def test_not_a_scenario():
    open("undecorated_test_ran.txt", "w").close()
'''

RETRY_SOURCE = '''
import functools


def retry(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return func(*args, **kwargs)

    return wrapper


def retry_times(times):
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            return list(func(*args, **kwargs) for _ in range(times))[-1]

        return wrapper

    return decorator


def chain(first, second):
    def run(value):
        return second(first(value))

    return run
'''

PAYMENTS_SOURCE = '''
import vendorlib

from shop.retry import chain, retry, retry_times


def charge_card(amount):
    return amount


def send_receipt(amount):
    return amount


retrying_charge = retry(charge_card)
retrying_receipt = retry(send_receipt)
guarded_charge = vendorlib.guarded(charge_card)
charge_then_receipt = chain(charge_card, send_receipt)


def pay(amount):
    return retrying_charge(amount)


def send(amount):
    return retrying_receipt(amount)


def checkout(amount):
    return pay(amount)


def notify(amount):
    return send(amount)


@retry_times(times=2)
def refund(amount):
    return charge_card(amount)
'''

VENDORLIB = '''
def guarded(func):
    def inner(*args, **kwargs):
        return func(*args, **kwargs)

    return inner
'''

RETRY_SCENARIOS = '''
from codeflows import golden_scenario
from shop.payments import charge_then_receipt, checkout, guarded_charge, notify, refund


@golden_scenario("shopper checks out and is notified")
def test_shopper_checks_out_and_is_notified():
    assert checkout(5) == 5
    assert notify(6) == 6


@golden_scenario("shopper is refunded")
def test_shopper_is_refunded():
    assert refund(7) == 7
    assert charge_then_receipt(8) == 8
    assert guarded_charge(9) == 9
'''

INVOICE_FILE = "src/shop/invoice.py"
PAYS_QUALNAME = "test_scenarios:test_customer_pays_invoice"
CANCELS_QUALNAME = "test_scenarios:test_customer_cancels_order"
DISPUTES_QUALNAME = "test_scenarios:test_customer_disputes_receipt"
BROWSES_QUALNAME = "test_scenarios:test_customer_browses_catalog"
CATALOG_FILE = "src/shop/catalog.py"


def write_shop_repo(repo: Path, catalog_source: str) -> Path:
    files = {
        "pyproject.toml": PYPROJECT,
        "src/shop/__init__.py": "",
        "src/shop/pricing.py": PRICING,
        INVOICE_FILE: INVOICE,
        CATALOG_FILE: catalog_source,
        "src/shop/retry.py": RETRY_SOURCE,
        "src/shop/payments.py": PAYMENTS_SOURCE,
        "vendor/vendorlib.py": VENDORLIB,
        "tests/test_scenarios.py": SCENARIOS,
        "tests/test_retry_scenarios.py": RETRY_SCENARIOS,
    }
    for relative_path, content in files.items():
        path = repo / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content).lstrip())
    return repo


def record_browse_graph(repo: Path) -> CodeGraph:
    codeflow = Codeflow(repo, run_command=(sys.executable, "-m", "pytest", "-p", "no:cacheprovider"))
    return codeflow.graphs_at()["customer browses catalog"]


@pytest.fixture(scope="module")
def fixture_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return write_shop_repo(tmp_path_factory.mktemp("shop-repo"), CATALOG)


@pytest.fixture(scope="module")
def graphs(fixture_repo: Path) -> dict[str, CodeGraph]:
    codeflow = Codeflow(fixture_repo, run_command=(sys.executable, "-m", "pytest", "-p", "no:cacheprovider"))
    return codeflow.graphs_at()


def test_only_golden_scenarios_ran(graphs: dict[str, CodeGraph], fixture_repo: Path) -> None:
    assert set(graphs) == {
        "customer pays invoice",
        "customer cancels order",
        "customer disputes receipt",
        "customer browses catalog",
        "shopper checks out and is notified",
        "shopper is refunded",
    }
    assert not (fixture_repo / "undecorated_test_ran.txt").exists()


def test_outcomes(graphs: dict[str, CodeGraph]) -> None:
    assert graphs["customer pays invoice"].outcome == "passed"
    assert graphs["customer cancels order"].outcome == "failed"
    assert graphs["customer pays invoice"].recording_error is None
    assert graphs["customer cancels order"].recording_error is None


def test_passing_scenario_edges(graphs: dict[str, CodeGraph]) -> None:
    invoice = "shop.invoice:"
    expected = {
        (PAYS_QUALNAME, f"{invoice}Invoice.__init__"): 1,
        (PAYS_QUALNAME, f"{invoice}Invoice.amount"): 1,
        (PAYS_QUALNAME, f"{invoice}Invoice.render"): 1,
        (PAYS_QUALNAME, f"{invoice}cheapest_first"): 1,
        (PAYS_QUALNAME, f"{invoice}sum_prices"): 1,
        (PAYS_QUALNAME, f"{invoice}doubled"): 1,
        (PAYS_QUALNAME, f"{invoice}listed_prices"): 1,
        # amount runs twice (directly and through render), each time over two items
        (f"{invoice}Invoice.amount", f"{invoice}price_of"): 4,
        (f"{invoice}price_of", "shop.pricing:total"): 4,
        ("shop.pricing:total", "shop.pricing:tax"): 4,
        (f"{invoice}Invoice.render", f"{invoice}Invoice.amount"): 1,
        (f"{invoice}Invoice.render", "json:dumps"): 1,
        # sorted is a builtin, so its key calls are attributed to the repo caller
        (f"{invoice}cheapest_first", f"{invoice}by_price"): 2,
        (f"{invoice}sum_prices", "_functools:reduce"): 1,
        ("_functools:reduce", f"{invoice}combine"): 1,
        # the lambda is called from a list comprehension folded into doubled
        (f"{invoice}doubled", f"{invoice}doubled.<locals>.<lambda>"): 3,
        # a generator counts once however many times it is resumed
        (f"{invoice}listed_prices", f"{invoice}prices"): 1,
    }
    assert graphs["customer pays invoice"].edges == expected


def test_failing_scenario_edges(graphs: dict[str, CodeGraph]) -> None:
    assert graphs["customer cancels order"].edges == {
        (CANCELS_QUALNAME, "shop.invoice:Invoice.__init__"): 1,
        (CANCELS_QUALNAME, "shop.invoice:Invoice.amount"): 1,
    }


def test_pytest_assertion_helpers_are_not_recorded(graphs: dict[str, CodeGraph]) -> None:
    graph = graphs["customer disputes receipt"]
    assert graph.outcome == "failed"
    assert graph.edges == {(DISPUTES_QUALNAME, "shop.invoice:Receipt.__init__"): 1}
    nodes = {name for edge in graph.edges for name in edge}
    assert not any(name.startswith(("_pytest", "pytest", "pluggy")) for name in nodes)


def test_node_info_is_exactly_the_edge_nodes(graphs: dict[str, CodeGraph]) -> None:
    for graph in graphs.values():
        assert set(graph.node_info) == {name for edge in graph.edges for name in edge}


def test_node_info_of_repo_method(graphs: dict[str, CodeGraph], fixture_repo: Path) -> None:
    info = graphs["customer pays invoice"].node_info["shop.invoice:Invoice.render"]
    source_lines = (fixture_repo / INVOICE_FILE).read_text().splitlines()
    start = source_lines.index("    def render(self):") + 1
    assert (info.kind, info.parent, info.file) == ("method", "shop.invoice:Invoice", INVOICE_FILE)
    assert (info.start_line, info.end_line) == (start, start + 1)
    assert info.fingerprint is not None and len(info.fingerprint) == 64


def test_node_info_of_function_lambda_and_root(graphs: dict[str, CodeGraph]) -> None:
    node_info = graphs["customer pays invoice"].node_info
    price_of = node_info["shop.invoice:price_of"]
    assert (price_of.kind, price_of.parent, price_of.file) == ("function", "shop.invoice", INVOICE_FILE)
    lambda_info = node_info["shop.invoice:doubled.<locals>.<lambda>"]
    assert lambda_info.kind == "function"
    assert lambda_info.fingerprint is not None
    root = node_info[PAYS_QUALNAME]
    assert (root.kind, root.file) == ("function", "tests/test_scenarios.py")


def test_node_info_of_library_nodes(graphs: dict[str, CodeGraph]) -> None:
    dumps = graphs["customer pays invoice"].node_info["json:dumps"]
    assert (dumps.kind, dumps.parent, dumps.file) == ("library", "json", None)
    assert (dumps.start_line, dumps.end_line, dumps.fingerprint) == (None, None, None)


def test_fingerprints_differ_between_different_functions(graphs: dict[str, CodeGraph]) -> None:
    node_info = graphs["customer pays invoice"].node_info
    assert node_info["shop.invoice:by_price"].fingerprint != node_info["shop.invoice:price_of"].fingerprint


def test_json_round_trip(graphs: dict[str, CodeGraph]) -> None:
    for graph in graphs.values():
        restored = CodeGraph.from_dict(json.loads(json.dumps(graph.to_dict())))
        assert restored == graph


def test_decorated_test_passes_under_plain_pytest(fixture_repo: Path) -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-k", "customer_pays", "-W", "error"],
        cwd=fixture_repo,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "1 passed" in completed.stdout
    assert "warning" not in completed.stdout.lower()


def test_decorator_returns_function_unchanged_and_adds_no_marker() -> None:
    def scenario() -> None:
        return None

    assert golden_scenario("name")(scenario) is scenario
    assert scenario.__codeflows_scenario__ == "name"
    assert not hasattr(scenario, "pytestmark")


def test_duplicate_scenario_names_are_an_error(tmp_path: Path) -> None:
    (tmp_path / "test_dupes.py").write_text(
        "from codeflows import golden_scenario\n"
        "@golden_scenario('same')\ndef test_a(): pass\n"
        "@golden_scenario('same')\ndef test_b(): pass\n"
    )
    codeflow = Codeflow(tmp_path, run_command=(sys.executable, "-m", "pytest", "-p", "no:cacheprovider"))
    with pytest.raises(CodeflowError, match="duplicate golden scenario name 'same'"):
        codeflow.graphs_at()


def test_no_scenarios_gives_empty_dict(tmp_path: Path) -> None:
    (tmp_path / "test_plain.py").write_text("def test_a(): pass\n")
    codeflow = Codeflow(tmp_path, run_command=(sys.executable, "-m", "pytest", "-p", "no:cacheprovider"))
    assert codeflow.graphs_at() == {}


def test_unexpected_pytest_exit_code_raises(tmp_path: Path) -> None:
    codeflow = Codeflow(tmp_path, run_command=(sys.executable, "-m", "pytest", "--no-such-option"))
    with pytest.raises(CodeflowError, match="no-such-option"):
        codeflow.graphs_at()


def test_generated_functions_edges(graphs: dict[str, CodeGraph]) -> None:
    assert graphs["customer browses catalog"].edges == {
        (BROWSES_QUALNAME, "shop.catalog:Item.__init__"): 1,
        (BROWSES_QUALNAME, "shop.catalog:Point.__new__"): 1,
        (BROWSES_QUALNAME, "shop.catalog:shout"): 1,
    }


def test_node_info_of_generated_methods(graphs: dict[str, CodeGraph], fixture_repo: Path) -> None:
    node_info = graphs["customer browses catalog"].node_info
    source_lines = (fixture_repo / CATALOG_FILE).read_text().splitlines()
    start = source_lines.index("@dataclass") + 1
    init = node_info["shop.catalog:Item.__init__"]
    assert (init.kind, init.parent, init.file) == ("method", "shop.catalog:Item", CATALOG_FILE)
    assert (init.start_line, init.end_line) == (start, start + 3)
    assert init.fingerprint is not None and len(init.fingerprint) == 64
    new = node_info["shop.catalog:Point.__new__"]
    assert (new.kind, new.parent, new.file) == ("method", "shop.catalog:Point", CATALOG_FILE)
    assert (new.start_line, new.end_line) == (None, None)
    assert new.fingerprint is not None


def test_node_info_of_unattached_generated_function(graphs: dict[str, CodeGraph]) -> None:
    shout = graphs["customer browses catalog"].node_info["shop.catalog:shout"]
    assert (shout.kind, shout.parent, shout.file) == ("generated", "shop.catalog", None)
    assert (shout.start_line, shout.end_line) == (None, None)
    assert shout.fingerprint is not None and len(shout.fingerprint) == 64


def test_generated_fingerprint_is_stable_and_follows_the_code(tmp_path: Path) -> None:
    first = record_browse_graph(write_shop_repo(tmp_path / "first", CATALOG))
    second = record_browse_graph(write_shop_repo(tmp_path / "second", CATALOG))
    extended = record_browse_graph(
        write_shop_repo(tmp_path / "extended", CATALOG.replace("    price: float\n", "    price: float\n    stock: int = 0\n"))
    )
    name = "shop.catalog:Item.__init__"
    assert first.node_info[name].fingerprint == second.node_info[name].fingerprint
    assert first.node_info[name].fingerprint != extended.node_info[name].fingerprint


NOTIFIED_QUALNAME = "test_retry_scenarios:test_shopper_checks_out_and_is_notified"
REFUNDED_QUALNAME = "test_retry_scenarios:test_shopper_is_refunded"
PAYMENTS = "shop.payments:"
RETRY_WRAPPER = "shop.retry:retry.<locals>.wrapper"
RETRY_TIMES_WRAPPER = "shop.retry:retry_times.<locals>.decorator.<locals>.wrapper"


def test_wrappers_are_named_after_the_function_they_wrap(graphs: dict[str, CodeGraph]) -> None:
    charge_wrapper = f"{RETRY_WRAPPER}[{PAYMENTS}charge_card]"
    receipt_wrapper = f"{RETRY_WRAPPER}[{PAYMENTS}send_receipt]"
    assert graphs["shopper checks out and is notified"].edges == {
        (NOTIFIED_QUALNAME, f"{PAYMENTS}checkout"): 1,
        (NOTIFIED_QUALNAME, f"{PAYMENTS}notify"): 1,
        (f"{PAYMENTS}checkout", f"{PAYMENTS}pay"): 1,
        (f"{PAYMENTS}pay", charge_wrapper): 1,
        (charge_wrapper, f"{PAYMENTS}charge_card"): 1,
        (f"{PAYMENTS}notify", f"{PAYMENTS}send"): 1,
        (f"{PAYMENTS}send", receipt_wrapper): 1,
        (receipt_wrapper, f"{PAYMENTS}send_receipt"): 1,
    }


def test_argument_decorator_chain_and_library_wrapper_edges(graphs: dict[str, CodeGraph]) -> None:
    refund_wrapper = f"{RETRY_TIMES_WRAPPER}[{PAYMENTS}refund]"
    library_wrapper = f"vendorlib:guarded.<locals>.inner[{PAYMENTS}charge_card]"
    assert graphs["shopper is refunded"].edges == {
        (REFUNDED_QUALNAME, refund_wrapper): 1,
        # the generator expression inside the wrapper is folded into the wrapper, which runs it twice
        (refund_wrapper, f"{PAYMENTS}refund"): 2,
        (f"{PAYMENTS}refund", f"{PAYMENTS}charge_card"): 2,
        # two function free variables keep the plain name
        (REFUNDED_QUALNAME, "shop.retry:chain.<locals>.run"): 1,
        ("shop.retry:chain.<locals>.run", f"{PAYMENTS}charge_card"): 1,
        ("shop.retry:chain.<locals>.run", f"{PAYMENTS}send_receipt"): 1,
        (REFUNDED_QUALNAME, library_wrapper): 1,
        (library_wrapper, f"{PAYMENTS}charge_card"): 1,
    }


def test_node_info_of_suffixed_nodes(graphs: dict[str, CodeGraph]) -> None:
    node_info = graphs["shopper checks out and is notified"].node_info
    wrapper = node_info[f"{RETRY_WRAPPER}[{PAYMENTS}charge_card]"]
    assert (wrapper.kind, wrapper.parent, wrapper.file) == ("function", "shop.retry", "src/shop/retry.py")
    assert (wrapper.start_line, wrapper.end_line) == (5, 7)
    assert wrapper.fingerprint is not None and len(wrapper.fingerprint) == 64
    other = node_info[f"{RETRY_WRAPPER}[{PAYMENTS}send_receipt]"]
    assert (other.start_line, other.end_line, other.fingerprint) == (5, 7, wrapper.fingerprint)
    library = graphs["shopper is refunded"].node_info[f"vendorlib:guarded.<locals>.inner[{PAYMENTS}charge_card]"]
    assert (library.kind, library.parent, library.file) == ("library", "vendorlib", None)
    assert (library.start_line, library.end_line, library.fingerprint) == (None, None, None)

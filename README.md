# codeflow

`codeflow` helps you understand how code changes affect important execution paths in your codebase.

## Install

Install from a local checkout into your project's dev dependencies (pytest must be in the same project):

```
uv add --dev /path/to/codeflow pytest
```

## Mark a scenario

We call important execution paths "golden scenarios".
Annotate an arbitrary function, and codeflow will trace its execution path between different versions of the code.

```python
from codeflow import golden_scenario
from shop.cart import Cart, Item
from shop.checkout import checkout


@golden_scenario("customer checks out")
def test_customer_checks_out():
    cart = Cart()
    cart.add(Item("book", 60.0, 2))
    cart.add(Item("pen", 3.5))
    checkout(cart, "ada")
```

## Diff

```
uv run codeflow diff --out diffs
uv run codeflow diff HEAD~1 HEAD --out diffs
uv run codeflow diff main my-branch --out diffs
```

## Notes

`--notes notes.json` (on `diff` and `show`) attaches a short note to nodes of the html pages. The file is a JSON object mapping node ids (for example `shop.discounts:DiscountPolicy.apply`) to note text, which appears, as plain text, in the details panel when the node is clicked. Keys that match no node in any scenario are listed on stderr. Other output formats ignore the notes.

## View

Open `diffs/<scenario>.html` in a browser.

Example output, from the shop example in [`examples/shop`](examples/shop/README.md):

![codeflow diff of the "customer checks out" scenario](examples/shop/diff.png)

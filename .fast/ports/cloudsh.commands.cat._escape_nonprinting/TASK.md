# Port `cloudsh.commands.cat._escape_nonprinting` to Rust

You're in a Rust crate fast-anything generated for this: `C:\Users\pwwan\github\cloudsh\.fast\ports\cloudsh.commands.cat._escape_nonprinting`.
Write `_escape_nonprinting` in `src/lib.rs` so it behaves **exactly** like the Python below, and runs fast.
Only edit files in this folder. Don't touch the Python project.

## The original (cloudsh/commands/cat.py:19)

```python
def _escape_nonprinting(line: bytes) -> bytes:
    """Render control and high bytes in caret/M- notation, as GNU cat -v does.

    Pure and allocation-light: one pass over the input, one output buffer.
    """
    chars = []
    for char in line:
        if char < 32 and char != 10:  # Not newline
            chars.append(b"^" + bytes([char + 64]))
        elif char == 127:
            chars.append(b"^?")
        elif char >= 128:
            chars.append(b"M-" + bytes([char - 128]))
        else:
            chars.append(bytes([char]))
    return b"".join(chars)
```

## Real calls

fast-anything recorded 500 real calls (out of 413,307 while the app ran). A few:

```
_escape_nonprinting(__import__('base64').b64decode("YW5zaSAbWzMxbXJlZBtbMG0K"))  ->  __import__('base64').b64decode("YW5zaSBeW1szMW1yZWReW1swbQo…
_escape_nonprinting(__import__('base64').b64decode("Y29udHJvbCABAgMgYnl0ZXMK"))  ->  __import__('base64').b64decode("Y29udHJvbCBeQV5CXkMgYnl0ZXM…
_escape_nonprinting(__import__('base64').b64decode("dGFiXklzZXBhcmF0ZWReSXZhbHVlcwo="))  ->  __import__('base64').b64decode("dGFiXklzZXBhcmF0ZWReSXZhbHV…
_escape_nonprinting(__import__('base64').b64decode("cGxhaW4gYXNjaWkgdGV4dCBsaW5lCg=="))  ->  __import__('base64').b64decode("cGxhaW4gYXNjaWkgdGV4dCBsaW5…
_escape_nonprinting(__import__('base64').b64decode("Cg=="))  ->  __import__('base64').b64decode("Cg==")
_escape_nonprinting(__import__('base64').b64decode("Y29udHJvbCABAgMgYnl0ZXMK"))  ->  __import__('base64').b64decode("Y29udHJvbCBeQV5CXkMgYnl0ZXM…
_escape_nonprinting(__import__('base64').b64decode("Cg=="))  ->  __import__('base64').b64decode("Cg==")
_escape_nonprinting(__import__('base64').b64decode("ZGVsIH8gY2hhcgo="))  ->  __import__('base64').b64decode("ZGVsIF4/IGNoYXIK")
```

## Rules

- Same result for every input, edge cases included: empty input, zero, negatives, NaN and infinity, non-ASCII text, very long input. verify tests these too.
- Python `str` indexes by Unicode code point: use `.chars()` (or bytes only after checking `is_ascii()`).
- Python ints don't overflow. `i64` is fine unless the recorded values are bigger.
- Float results are compared with a relative tolerance of 1e-9. Keep the same order of operations.
- Where Python raises, raise too (`PyValueError::new_err(...)`, `PyKeyError`, ...).
- Make it fast: no needless allocation or cloning, borrow inputs, `with_capacity`, fast paths for common cases.
- std only, unless a crate clearly pays off. Keep the function and module names as they are.

## Check

Run `cargo check` here. Then fast-anything builds the crate in release mode and replays all 500 recorded calls against it
(`fast-anything verify cloudsh.commands.cat._escape_nonprinting`).

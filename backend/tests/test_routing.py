from app.agents.routing import repeats


def test_repeats_ignores_code_blocks():
    code = "```php\n" + '<input type="number" name="x" value="1">\n' * 3 + "```"
    assert not repeats(code)
    assert repeats("questa riga è lunga abbastanza\n" * 3)

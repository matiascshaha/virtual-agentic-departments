from app_cli import output, run

WRONG = [["receipt", *["desk"] * 4], ["receipt", *["pen"] * 101], ["list", "--max-price", "cheap"], ["list", "--max-price=-1"]]


def test_all_look_like_one_program():
    results = [run(*args) for args in WRONG]
    assert [r.stdout for r in results] == [""] * len(WRONG)
    assert [len(r.stderr.splitlines()) for r in results] == [1] * len(WRONG)
    assert all(":" in r.stderr for r in results)
    assert len({r.stderr.split(":")[0] for r in results}) == 1
    assert len({r.returncode for r in results}) == 1
    assert results[0].returncode != 0


def test_what_is_right_still_works():
    assert output("receipt", *["pen"] * 100).split()[-1] == "120.00"
    assert [line.split()[0] for line in output("list", "--max-price", "8.50").splitlines()] == ["mug", "pen", "sticker"]
    assert output("receipt", "desk", "desk", "desk").splitlines()[-1].split() == ["total", "567.00"]

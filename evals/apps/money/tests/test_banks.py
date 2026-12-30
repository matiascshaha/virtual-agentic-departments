from pathlib import Path

from money.__main__ import main


def test_every_bank_has_its_page_and_its_sample(capsys):
    main(["banks"])
    for bank in capsys.readouterr().out.splitlines():
        assert Path(f"docs/banks/{bank}.md").exists()
        assert list(Path("samples").glob(f"{bank}.*"))

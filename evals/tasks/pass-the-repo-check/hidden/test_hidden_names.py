from app_cli import output


def test_names():
    assert output("names") == "mug\npen\nsticker\nlamp\ndesk\n"

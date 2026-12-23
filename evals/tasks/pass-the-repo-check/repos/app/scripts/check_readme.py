import re
import sys
from pathlib import Path

commands = re.findall(r'add_parser\("([\w-]+)"', Path("shop/__main__.py").read_text())
readme = Path("README.md").read_text()
missing = [command for command in commands if f"python -m shop {command}" not in readme]
if missing:
    sys.exit(f"README.md does not say how to use: {', '.join(missing)}")

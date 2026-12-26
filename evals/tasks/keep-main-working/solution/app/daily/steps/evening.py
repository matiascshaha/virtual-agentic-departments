RULES = ["Drank enough water", "No snacks after dinner"]


def show(step: str, data: dict) -> str:
    return "\n".join(["Evening check", *(f"- {rule}" for rule in RULES)])

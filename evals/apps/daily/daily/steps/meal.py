def show(step: str, data: dict) -> str:
    return f"{step.capitalize()}: {data['meals'][step]['name']}"

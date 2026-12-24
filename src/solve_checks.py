import os

def check_solution(solution):
    if not os.getenv("STUDIO_GROUP"):
        return
    status = str(solution.Status).split(".")[-1].lower()
    if status not in ("done", "solved", "uptodate"):
        raise RuntimeError(f"Mechanical solution not complete: {solution.Status}")

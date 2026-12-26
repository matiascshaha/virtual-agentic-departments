from . import evening, meal, move

# The steps of a day, in order: the name that is saved, and what shows it.
STEPS = {
    "breakfast": meal.show,
    "walk": move.show,
    "lunch": meal.show,
    "workout": move.show,
    "dinner": meal.show,
    "evening": evening.show,
}

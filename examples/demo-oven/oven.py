"""Demo oven controller used by Tracefold's "Try a demo project".

Rules:
- The target temperature must be between 50 and 250 °C, otherwise ValueError.
- start() is refused (RuntimeError) while the door is open.
- While running, update(temp) switches the heater on below target - 5 and off at or above target.
- Opening the door while running must stop the oven and switch the heater off immediately.
- cooking_time(weight_g) returns minutes: 2 minutes per 100 g, at least 5 minutes.
"""


class Oven:
    def __init__(self, target=180):
        self.set_target(target)
        self.running = False
        self.door_open = False
        self.heater_on = False

    def set_target(self, target):
        if not 50 <= target <= 250:
            raise ValueError("target must be between 50 and 250")
        self.target = target

    def start(self):
        if self.door_open:
            raise RuntimeError("close the door first")
        self.running = True

    def open_door(self):
        self.door_open = True
        if self.running:
            self.running = False

    def close_door(self):
        self.door_open = False

    def update(self, temp):
        if not self.running:
            self.heater_on = False
        elif temp < self.target - 5:
            self.heater_on = True
        elif temp >= self.target:
            self.heater_on = False
        return self.heater_on


def cooking_time(weight_g):
    """Minutes needed: 2 minutes per 100 g, never less than 5 minutes."""
    return max(5, round(weight_g / 100 * 2))

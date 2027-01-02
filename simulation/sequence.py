"""Each group ends at a breakpoint. Axis targets are absolute pulse counts."""

STAGES = ("Chụp ảnh", "Chuẩn bị", "Định vị dao", "Cắt", "Rút dao",
          "Định vị gắp", "Gắp", "Chuyển tới thùng", "Thả")


def cycle(plant, destination):
    opened = plant.cfg["servo_open_deg"]
    closed = plant.cfg["servo_closed_deg"]
    x, y, z = plant.pick_x, plant.pick_y, plant.depth
    right = max(plant.initial[3], plant.grip_steps(x + plant.gap + 1, 0))
    gx, gy, gz = (plant.grip_steps(value, i) for i, value in enumerate((x, y, z)))
    return [
        [("scan",)],
        [("move", 2, 0), ("move", 5, 0), ("servo", opened), ("move", 3, right)],
        [("move", 0, x), ("move", 1, y), ("move", 2, plant.approach)],
        [("plunge", 2, plant.cut_depth)],
        [("move", 2, 0), ("move", 0, plant.park)],
        [("move", 3, gx), ("move", 4, gy), ("move", 5, gz)],
        [("servo", closed), ("move", 5, 0)],
        [("move", 3, plant.grip_steps(plant.bins[destination - 1], 0)), ("move", 4, plant.grip_steps(plant.bin_y, 1))],
        [("move", 5, round(gz * .65)), ("servo", opened), ("move", 5, 0)],
    ]

"""Fill enclosed background components without crossing the mask boundary."""


def fill_enclosed(mask, max_area, occupied=None):
    import cv2
    import numpy as np

    # Padding joins all background that is connected to the image edge.
    background = np.pad((~mask).astype(np.uint8), 1, constant_values=1)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(background, connectivity=4)
    eligible = np.ones(count, dtype=bool)
    eligible[0] = False
    eligible[labels[0, 0]] = False
    if max_area:
        eligible &= stats[:, cv2.CC_STAT_AREA] <= max_area
    inner_labels = labels[1:-1, 1:-1]
    if occupied is not None:
        eligible[np.unique(inner_labels[occupied & ~mask])] = False
    added = eligible[inner_labels]
    return mask | added, int(eligible.sum()), int(added.sum())

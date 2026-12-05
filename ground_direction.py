"""Flat-ground pinhole approximation in units of camera height."""
from math import atan2, cos, degrees, hypot, radians, sin, tan


def ground(point, size, pitch, vertical_fov):
    width, height = size
    focal = height / (2 * tan(radians(vertical_fov) / 2))
    x = (point[0] - width / 2) / focal
    y = (point[1] - height / 2) / focal
    angle = radians(pitch)
    down = y * cos(angle) + sin(angle)
    if down <= 0.04:
        return None
    return x / down, (cos(angle) - y * sin(angle)) / down


def direction(origin, target):
    dx, forward = target[0] - origin[0], target[1] - origin[1]
    if hypot(dx, forward) < 1e-6:
        return None
    return degrees(atan2(dx, forward))


def forward_endpoint(origin, size, pitch, vertical_fov):
    width, height = size
    angle = radians(pitch)
    focal = height / (2 * tan(radians(vertical_fov) / 2))
    forward = origin[1] + 0.35
    depth = sin(angle) + forward * cos(angle)
    return (width / 2 + focal * origin[0] / depth,
            height / 2 + focal * (cos(angle) - forward * sin(angle)) / depth)

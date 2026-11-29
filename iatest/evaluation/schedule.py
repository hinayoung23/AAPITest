"""One decimal arrival grid for scheduling, slicing and half-open windows."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN


def decimal(value):
    return Decimal(str(value))


def arrival_total(phase):
    return int((decimal(phase['duration_seconds'])*decimal(phase['tasks_per_second'])).to_integral_value(rounding=ROUND_FLOOR))


def arrival_bounds(phase, lower, upper):
    rate, total = decimal(phase['tasks_per_second']), arrival_total(phase)
    lo = max(0, min(total, int((decimal(lower)*rate).to_integral_value(rounding=ROUND_CEILING))))
    hi = max(lo, min(total, int((decimal(upper)*rate).to_integral_value(rounding=ROUND_CEILING))))
    return lo, hi


def scheduled_index(phase, offset):
    # Old receipts stored index/rate as a JSON number. Recover that integer
    # identity instead of comparing the rounded offset with float boundaries.
    return int((decimal(offset)*decimal(phase['tasks_per_second'])).to_integral_value(rounding=ROUND_HALF_EVEN))


def window_intervals(duration, width):
    end, step = decimal(duration), decimal(width)
    for index in range(window_count(duration, width)):
        yield index, index*step, min(end, (index+1)*step)


def window_count(duration, width):
    return int((decimal(duration)/decimal(width)).to_integral_value(rounding=ROUND_CEILING))


def striped_count(spec, lower, upper):
    part = spec.get('distribution_slice', {})
    count, index = part.get('node_count', 1), part.get('node_index', 0)
    prefix = lambda bound: max(0, (bound-index+count-1)//count)
    return prefix(upper)-prefix(lower)

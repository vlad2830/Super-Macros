from fractions import Fraction


def scaled_offsets(events, speed):
    factor = Fraction(str(speed))
    return [event.t_ns * factor.denominator // factor.numerator for event in events]


def total_ns(duration_ns, options):
    if not options.repeats:
        return None
    return options.lead_ms * 1_000_000 + duration_ns * options.repeats + (
        options.repeats - 1
    ) * options.gap_ms * 1_000_000

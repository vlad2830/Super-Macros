from dataclasses import replace


def rebase(events, start_ns=0):
    if not events:
        return []
    delta = start_ns - events[0].t_ns
    return [replace(event, t_ns=event.t_ns + delta) for event in events]


def cap_pauses(events, maximum):
    result = []
    before = elapsed = 0
    for event in events:
        elapsed += min(event.t_ns - before, maximum)
        before = event.t_ns
        result.append(replace(event, t_ns=elapsed))
    return result


def move_rows(events, rows, direction):
    order = list(range(len(events)))
    chosen = set(rows)
    indices = sorted(chosen, reverse=direction > 0)
    for index in indices:
        target = index + direction
        if 0 <= target < len(order) and target not in chosen:
            order[index], order[target] = order[target], order[index]
            chosen.remove(index)
            chosen.add(target)
    result = [replace(events[source], t_ns=events[index].t_ns)
              if source != index else events[index] for index, source in enumerate(order)]
    return result, sorted(chosen)

"""Explicit, UI-only dependencies for silent input restoration.

Callbacks must only update local choices, limits, units or presentation. Never
connect instrument actions here or replay a widget's normal Qt signals.
"""

def bind_restore(widget, *, after=(), changed=None, finished=None):
    binding = getattr(widget, '_input_restore', None)
    if binding is None:
        binding = widget._input_restore = dict(after=[], changed=None, finished=None)
    for dependency in after:
        if not any(dependency is item for item in binding['after']):
            binding['after'].append(dependency)
    if changed is not None: binding['changed'] = changed
    if finished is not None: binding['finished'] = finished


def ordered_fields(fields):
    """Keep existing persistence keys; only change application order."""
    by_id = {id(widget): key for key, widget in fields.items()}
    result = {}; visiting = set()
    def visit(key):
        if key in result: return
        if key in visiting: raise ValueError('Cyclic input restoration dependency: ' + key)
        visiting.add(key)
        for dependency in getattr(fields[key], '_input_restore', {}).get('after', ()):
            parent = by_id.get(id(dependency))
            if parent is not None: visit(parent)
        visiting.remove(key)
        result[key] = fields[key]
    for key in fields: visit(key)
    return result

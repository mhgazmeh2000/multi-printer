"""Shared whitelist-based sorting for table APIs.

Every list endpoint passes ``sort_by``/``sort_order`` through this module so the
validate-column rule lives in one place. Column names are never taken from user
input directly: they are looked up in a static ``{public_key: sql_expression}``
map before reaching ``ORDER BY`` (SQL-injection safe). Every database sort adds
a deterministic tie-breaker so equal values keep a stable order.

For file-backed lists (SMS history, aggregated alerts) ``sort_items`` applies
the same whitelist and direction rules in Python with a stable secondary key.
"""

_DIRECTIONS = {
    "asc": "ASC",
    "ascending": "ASC",
    "oldest": "ASC",
    "old": "ASC",
    "desc": "DESC",
    "descending": "DESC",
    "newest": "DESC",
    "new": "DESC",
}

_DEFAULT_TIE_BREAKER = "id ASC"


def normalize_sort_params(sort_by, sort_order, allowed, default_by=None,
                          default_order="DESC"):
    """Validate ``sort_by``/``sort_order`` against ``allowed`` keys.

    Returns ``(by, order)`` where ``by`` is a key of ``allowed`` (or ``None``)
    and ``order`` is ``"ASC"`` or ``"DESC"``.
    """

    allowed_keys = allowed.keys() if hasattr(allowed, "keys") else allowed
    key = str(sort_by or "").strip().lower()
    if key not in allowed_keys:
        key = default_by if default_by in allowed_keys else None
    direction = str(sort_order or "").strip().lower()
    order = _DIRECTIONS.get(
        direction,
        default_order if default_order in ("ASC", "DESC") else "DESC",
    )
    return key, order


def order_sql(sort_by, sort_order, column_map, default_by=None,
              default_order="DESC", tie_breaker=_DEFAULT_TIE_BREAKER):
    """Return a safe `` ORDER BY ...`` clause (or ``""`` when no valid column).

    ``column_map`` values are static SQL expressions written by the caller;
    the public key and the direction are validated before they reach SQL.
    ``tie_breaker`` is appended as a secondary sort key for stable ordering
    when the primary values are equal (pass ``None`` to disable it).
    """

    by, order = normalize_sort_params(sort_by, sort_order, column_map,
                                      default_by=default_by,
                                      default_order=default_order)
    if not by:
        return ""
    primary = column_map[by].strip()
    parts = [f"{primary} {order}"]
    tie = str(tie_breaker or "").strip()
    if tie and primary.lower() != tie.split()[0].strip().lower():
        parts.append(tie)
    return " ORDER BY " + ", ".join(parts)


def _comparable(value):
    """Map a Python value to a sortable tuple that never raises on mixed types."""

    if value is None:
        return (1, 0, "")
    if isinstance(value, bool):
        return (0, 1, int(value))
    if isinstance(value, (int, float)):
        return (0, 2, float(value))
    return (0, 3, str(value).lower())


def sort_items(items, sort_by, sort_order, getter_map, default_by=None,
               default_order="DESC", tie_breaker=None):
    """Sort an in-memory list with whitelist validation and a stable tie-break.

    ``getter_map`` maps each public key to a callable ``item -> value``.
    ``tie_breaker`` is an optional callable (or key in ``getter_map``) used as
    the secondary ascending key so equal primary values stay deterministic.
    """

    key, order = normalize_sort_params(sort_by, sort_order, getter_map,
                                       default_by=default_by,
                                       default_order=default_order)
    if not key:
        return list(items)
    seq = list(items)
    if tie_breaker is not None:
        tie_getter = (getter_map[tie_breaker]
                      if isinstance(tie_breaker, str) and tie_breaker in getter_map
                      else tie_breaker)
        if callable(tie_getter):
            seq = sorted(seq, key=lambda item: _comparable(tie_getter(item)))
    seq.sort(key=lambda item: _comparable(getter_map[key](item)),
             reverse=(order == "DESC"))
    return seq

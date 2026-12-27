"""Parser für das Prometheus-Textformat und Modell der Metriken von Authelia.

Dieses Modul importiert Home Assistant nicht. Die Endungen ``_total`` und ``_seconds`` hängen von
der Version von Authelia ab. Deshalb nutzt das Modell kurze Namen, zum Beispiel ``authn`` für
``authelia_authn_total``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math

PREFIX = "authelia_"
_HISTOGRAM_SUFFIXES = ("_bucket", "_sum", "_count")
_SUMMARY_SUFFIXES = ("_sum", "_count")


class MetricsParseError(ValueError):
    pass


Labels = tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class Sample:
    name: str
    labels: Labels
    value: float

    def label(self, key: str) -> str | None:
        for k, v in self.labels:
            if k == key:
                return v
        return None

    def matches(self, filters: dict[str, str]) -> bool:
        return all(self.label(k) == v for k, v in filters.items())


@dataclass(slots=True)
class MetricFamily:
    name: str
    type: str = "untyped"
    help: str = ""
    samples: list[Sample] = field(default_factory=list)


def _parse_value(raw: str) -> float:
    match raw:
        case "+Inf" | "Inf":
            return math.inf
        case "-Inf":
            return -math.inf
        case "NaN":
            return math.nan
    try:
        return float(raw)
    except ValueError as err:
        raise MetricsParseError(f"Ungültiger Wert: {raw!r}") from err


def _parse_labels(text: str, pos: int, line: str) -> tuple[Labels, int]:
    """``pos`` ist die Position von ``{``."""
    labels: list[tuple[str, str]] = []
    pos += 1
    length = len(text)
    while True:
        while pos < length and text[pos] in " ,":
            pos += 1
        if pos >= length:
            raise MetricsParseError(f"Label-Block nicht geschlossen: {line!r}")
        if text[pos] == "}":
            return tuple(labels), pos + 1
        eq = text.find("=", pos)
        if eq == -1:
            raise MetricsParseError(f"Label ohne '=': {line!r}")
        key = text[pos:eq].strip()
        pos = eq + 1
        if pos >= length or text[pos] != '"':
            raise MetricsParseError(f"Label-Wert ohne Anführungszeichen: {line!r}")
        pos += 1
        value_chars: list[str] = []
        while True:
            if pos >= length:
                raise MetricsParseError(f"Label-Wert nicht geschlossen: {line!r}")
            char = text[pos]
            if char == "\\" and pos + 1 < length:
                nxt = text[pos + 1]
                value_chars.append({"n": "\n", '"': '"', "\\": "\\"}.get(nxt, nxt))
                pos += 2
                continue
            if char == '"':
                pos += 1
                break
            value_chars.append(char)
            pos += 1
        labels.append((key, "".join(value_chars)))


def _parse_sample_line(line: str) -> Sample:
    brace = line.find("{")
    space = line.find(" ")
    if brace != -1 and (space == -1 or brace < space):
        name = line[:brace]
        labels, pos = _parse_labels(line, brace, line)
        rest = line[pos:].split()
    else:
        parts = line.split()
        name, labels, rest = parts[0], (), parts[1:]
    if not rest:
        raise MetricsParseError(f"Sample ohne Wert: {line!r}")
    # Der Parser ignoriert den optionalen Zeitstempel in rest[1].
    return Sample(name=name, labels=labels, value=_parse_value(rest[0]))


def parse_prometheus_text(text: str) -> dict[str, MetricFamily]:
    families: dict[str, MetricFamily] = {}

    def family_for(sample_name: str) -> MetricFamily:
        if sample_name in families:
            return families[sample_name]
        for suffix in (*_HISTOGRAM_SUFFIXES, "_total", "_created"):
            if sample_name.endswith(suffix):
                base = sample_name[: -len(suffix)]
                fam = families.get(base)
                if fam is not None and fam.type in ("histogram", "summary", "counter"):
                    return fam
        fam = MetricFamily(name=sample_name)
        families[sample_name] = fam
        return fam

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            parts = line.split(None, 3)
            if len(parts) >= 3 and parts[1] in ("TYPE", "HELP"):
                fam = families.setdefault(parts[2], MetricFamily(name=parts[2]))
                if parts[1] == "TYPE" and len(parts) == 4:
                    fam.type = parts[3].strip()
                elif parts[1] == "HELP":
                    fam.help = parts[3] if len(parts) == 4 else ""
            continue
        sample = _parse_sample_line(line)
        family_for(sample.name).samples.append(sample)

    if not any(f.samples for f in families.values()):
        raise MetricsParseError("Keine Samples in der Antwort gefunden")
    return families


def normalize_name(name: str) -> str:
    """``authelia_authn_duration_seconds`` -> ``authn_duration``

    Andere Familien (``go_*``, ``process_*``) behalten ihren Namen. Sonst haben
    ``go_memstats_alloc_bytes_total`` und ``go_memstats_alloc_bytes`` den gleichen Namen.
    """
    if not name.startswith(PREFIX):
        return name
    name = name[len(PREFIX) :]
    for suffix in ("_total", "_seconds"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name


@dataclass(frozen=True, slots=True)
class Histogram:
    """Zählt seit dem Start von Authelia."""

    buckets: tuple[tuple[float, float], ...]  # (le, kumulative Anzahl), sortiert
    sum: float
    count: float

    @property
    def average(self) -> float | None:
        return self.sum / self.count if self.count else None

    def quantile(self, q: float) -> float | None:
        """Rechnet wie ``histogram_quantile`` in PromQL."""
        return estimate_quantile(self.buckets, q)

    def minus(self, older: Histogram) -> Histogram | None:
        """Liefert None nach einem Reset der Zähler."""
        if self.count < older.count:
            return None
        old = dict(older.buckets)
        buckets = tuple((le, cnt - old.get(le, 0.0)) for le, cnt in self.buckets)
        return Histogram(buckets, self.sum - older.sum, self.count - older.count)


def estimate_quantile(
    buckets: tuple[tuple[float, float], ...], q: float
) -> float | None:
    """Interpoliert linear innerhalb des Buckets."""
    if not buckets:
        return None
    total = buckets[-1][1]
    if total <= 0:
        return None
    rank = q * total
    prev_le, prev_count = 0.0, 0.0
    for le, count in buckets:
        if count >= rank:
            if math.isinf(le):
                return prev_le  # Dieser Bucket hat keine obere Grenze.
            if count == prev_count:
                return le
            return prev_le + (le - prev_le) * (rank - prev_count) / (count - prev_count)
        prev_le, prev_count = le, count
    return prev_le


class AutheliaMetrics:
    def __init__(self, families: dict[str, MetricFamily]) -> None:
        self._families: dict[str, MetricFamily] = {}
        self.raw_family_names = sorted(families)
        for fam in families.values():
            if fam.samples:
                self._families[normalize_name(fam.name)] = fam

    @classmethod
    def from_text(cls, text: str) -> AutheliaMetrics:
        return cls(parse_prometheus_text(text))

    @property
    def has_authelia_metrics(self) -> bool:
        return any(n.startswith(PREFIX) for n in self.raw_family_names)

    def has(self, name: str) -> bool:
        return name in self._families

    def family(self, name: str) -> MetricFamily | None:
        return self._families.get(name)

    def label_values(self, name: str, label: str) -> set[str]:
        fam = self._families.get(name)
        if fam is None:
            return set()
        return {v for s in fam.samples if (v := s.label(label)) is not None}

    def value(self, name: str, **filters: str) -> float | None:
        """Liefert die Summe aller passenden Samples.

        None: Die Familie fehlt.
        0.0: Die Familie existiert, aber kein Label passt.
        Bei einem Histogramm gilt die Summe von ``_count``.
        """
        fam = self._families.get(name)
        if fam is None:
            return None
        total = 0.0
        for sample in fam.samples:
            if fam.type in ("histogram", "summary") and not sample.name.endswith("_count"):
                continue
            if sample.name.endswith("_created"):
                continue
            if sample.matches(filters):
                total += sample.value
        return total

    def histogram(self, name: str, **filters: str) -> Histogram | None:
        fam = self._families.get(name)
        if fam is None:
            return None
        buckets: dict[float, float] = {}
        total_sum = 0.0
        total_count = 0.0
        found = False
        for sample in fam.samples:
            if not sample.matches(filters):
                continue
            if sample.name.endswith("_bucket"):
                le_raw = sample.label("le")
                if le_raw is None:
                    continue
                le = _parse_value(le_raw)
                buckets[le] = buckets.get(le, 0.0) + sample.value
                found = True
            elif sample.name.endswith("_sum"):
                total_sum += sample.value
                found = True
            elif sample.name.endswith("_count"):
                total_count += sample.value
                found = True
        if not found:
            return Histogram((), 0.0, 0.0)
        return Histogram(tuple(sorted(buckets.items())), total_sum, total_count)

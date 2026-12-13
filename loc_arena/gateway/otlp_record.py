"""The OpenTelemetry Collector's file of the gateway's access log: its lines, parsed into records.

The Collector's file exporter writes one JSON line per batch it receives (OTLP's JSON encoding), and each
batch holds the records of one or more scopes; the gateway's are those of ``ACCESS_LOG_SCOPE``.
"""

from collections.abc import Iterable, Iterator

from pydantic import BaseModel, ConfigDict, Field

ACCESS_LOG_SCOPE = "agentgateway.access"  # the OTLP scope of agentgateway's access-log records


class _OtlpPart(BaseModel):
    """A part of a line of the Collector's OTLP JSON, which holds more than the gateway's reader reads."""

    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - the Collector writes fields of its own
    )


class OtlpValue(_OtlpPart):
    """An OTLP attribute value, in the Collector's JSON: one of its typed fields is set."""

    string: str | None = Field(default=None, alias="stringValue")
    integer: int | None = Field(default=None, alias="intValue")


class OtlpAttribute(_OtlpPart):
    """One attribute of an OTLP record."""

    key: str
    value: OtlpValue


class OtlpLogRecord(_OtlpPart):
    """One OTLP log record: here, one request's access-log record."""

    observed_nanoseconds: int = Field(alias="observedTimeUnixNano")
    attributes: list[OtlpAttribute] = Field(default_factory=list)

    def text(self, key: str) -> str | None:
        """The string attribute ``key``, if the record has it."""
        return next((attribute.value.string for attribute in self.attributes if attribute.key == key), None)

    def integer(self, key: str) -> int | None:
        """The integer attribute ``key``, if the record has it."""
        return next((attribute.value.integer for attribute in self.attributes if attribute.key == key), None)


class OtlpScope(_OtlpPart):
    """The instrumentation scope of a batch of records."""

    name: str = ""


class OtlpScopeLogs(_OtlpPart):
    """The records of one scope."""

    scope: OtlpScope = Field(default_factory=OtlpScope)
    records: list[OtlpLogRecord] = Field(default_factory=list, alias="logRecords")


class OtlpResourceLogs(_OtlpPart):
    """The records of one exporting process."""

    scope_logs: list[OtlpScopeLogs] = Field(default_factory=list, alias="scopeLogs")


class OtlpExport(_OtlpPart):
    """One line the Collector's file exporter writes: one batch it received."""

    resource_logs: list[OtlpResourceLogs] = Field(default_factory=list, alias="resourceLogs")


def read_records(lines: Iterable[str]) -> Iterator[OtlpLogRecord]:
    """The gateway's access-log records in lines of the Collector's file, in the order it wrote them."""
    return (
        record
        for line in lines
        if line.strip()
        for resource in OtlpExport.model_validate_json(line).resource_logs
        for scope in resource.scope_logs
        if scope.scope.name == ACCESS_LOG_SCOPE
        for record in scope.records
    )

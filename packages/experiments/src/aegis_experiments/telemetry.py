"""Local OpenTelemetry spans. Never export exceptions or request bodies."""

import json
import logging
from collections.abc import Sequence

from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)


class SafeLog(SpanExporter):
    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        for span in spans:
            if span.context and span.end_time and span.start_time:
                logging.getLogger("aegis.spans").info(
                    json.dumps(
                        {
                            "operation": span.name,
                            "trace_id": format(span.context.trace_id, "032x"),
                            "span_id": format(span.context.span_id, "016x"),
                            "parent": format(span.parent.span_id, "016x")
                            if span.parent
                            else None,
                            "elapsed_ms": (span.end_time - span.start_time) / 1e6,
                            "status": span.status.status_code.name,
                            "run_id": (span.attributes or {}).get("run_id"),
                        }
                    )
                )
        return SpanExportResult.SUCCESS


logging.getLogger("aegis.spans").setLevel(logging.INFO)
provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(SafeLog()))
tracer = provider.get_tracer("aegis.experiments")

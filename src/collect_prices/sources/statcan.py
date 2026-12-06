"""Statistics Canada: one download of table 18-10-0245-01 per ISO week (politeness 13.2).

The job has one task per week, the table zip. The scheduler makes it at most one
request per week, and the client sends it as a conditional request: a 304 costs
almost nothing. The zip is larger than a page, so this source has its own body limit.
"""

from typing import ClassVar

from collect_prices import statcan
from collect_prices.http import RequestFailed, SourceSpec
from collect_prices.scheduler import SourceJob, Task
from collect_prices.sources.base import SourceContext

HOST = "www150.statcan.gc.ca"
ZIP_ACCEPT = "application/zip,application/octet-stream;q=0.9,*/*;q=0.5"
MAX_ZIP_BYTES = 10 * 1024 * 1024  # the table is about 1.7 MB


class StatcanAdapter:
    name: ClassVar[str] = "statcan"
    uses_network: ClassVar[bool] = True

    def spec(self, key: str) -> SourceSpec:
        return SourceSpec(key, frozenset({HOST}), max_body_bytes=MAX_ZIP_BYTES)

    def job(self, context: SourceContext) -> SourceJob:
        spec = self.spec(context.source.key)
        return SourceJob(
            spec, [(None, statcan.TABLE_URL)], lambda task: self._execute(context, spec, task)
        )

    def _execute(self, context: SourceContext, spec: SourceSpec, task: Task) -> str:
        client = context.client
        response = client.get(spec, task.url, accept=ZIP_ACCEPT)
        if response.status in {404, 410}:
            return "gone"
        if response.not_modified:
            return "not_modified"
        try:
            statcan.import_table(context.conn, response.body, client.clock.now())
        except statcan.StatcanError as error:
            # The validators are not kept, so next week asks in full (politeness 10.2).
            # It counts for the breaker (politeness 9.1).
            client.report_unparsable(spec, task.url, response.body)
            raise RequestFailed(f"table 18-10-0245-01: {error}") from error
        client.save_validators(response)
        client.report_parsed(spec)
        return "done"

    def is_product_url(self, url: str) -> bool:
        return url == statcan.TABLE_URL

    def product_id_from_url(self, url: str) -> str:
        return url

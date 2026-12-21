"""Overall resource use of one isolated worker."""

import resource
import time


def resources(start, cpu):
    return dict(
        start_ns=start,
        end_ns=time.monotonic_ns(),
        cpu_ns=time.process_time_ns() - cpu,
        process_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    )

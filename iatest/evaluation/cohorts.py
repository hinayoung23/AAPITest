"""Full-cohort accounting shared by single-host and distributed workloads."""


def cohort_counts(samples, denominator):
    if type(denominator) is not int or denominator < len(samples):
        raise ValueError('Cohort denominator is smaller than observed samples')
    passed = sum(s['quality_verdict'] == 'passed' and s['remote_status'] == 'completed' for s in samples)
    failed = sum(s['quality_verdict'] == 'failed' for s in samples)
    unknown = denominator - passed - failed
    return {'planned': denominator, 'assessed': passed + failed, 'unknown': unknown,
            'passed': passed, 'failed': failed, 'missing_samples': denominator - len(samples),
            'lower': passed / denominator if denominator else None,
            'upper': (passed + unknown) / denominator if denominator else None}

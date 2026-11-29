import copy

import pytest

from iatest.evaluation.soak_guard import Guard, evaluation_memory_admission
from test_openclaw_soak_monitor import sample


def test_queued_placeholder_is_not_a_cancelled_invocation_or_unknown_usage():
    from iatest.evaluation.service import unstarted
    from iatest.evaluation.soak_guard import trial_is_terminal, trial_observations
    queued=unstarted({'trial_id':'queued'})
    assert not trial_is_terminal(queued)
    result=trial_observations([queued])
    assert result['trials_observed']==0 and not result['target_failure'] and not result['usage_unknown']
    cancelled={**queued,'execution':{'status':'cancelled','reason_code':'cancelled'}}
    assert trial_is_terminal(cancelled)
    result=trial_observations([cancelled])
    assert result['target_failure'] and result['usage_unknown']


def profile(peak=1444, idle=55):
    result=[]
    for stamp,value,active in [(0,55,0),(30,peak,1),(60,1165,1),(90,idle,0),(120,idle,0),(150,idle,0)]:
        row=sample(stamp);row['active_evaluation_trials']=active
        row['resources']['evaluation_rss_mib']=value;result.append(row)
    return result


def test_business_qualification_cannot_authorize_an_incompatible_budget():
    rows=profile();before=copy.deepcopy(rows)
    result=evaluation_memory_admission(rows,sample(),1024)
    assert not result['passed'] and result['reasons']==['evaluation_memory_budget_incompatible']
    assert result['peak_active_rss_mib']==1444 and result['required_with_headroom_mib']==1805
    assert rows==before  # old measurements/qualification verdicts must not be rewritten
    result=evaluation_memory_admission(rows,sample(),2048)
    assert result['passed'] and result['host_budget_fraction']<.1 and result['recovered_seconds']==60


def test_below_limit_peak_still_requires_headroom_before_soak():
    result=evaluation_memory_admission(profile(peak=1900),sample(),2048)
    assert not result['passed'] and 'evaluation_memory_budget_incompatible' in result['reasons']
    assert result['required_with_headroom_mib']==2375


def test_leaked_idle_memory_is_not_accepted_as_a_normal_active_peak():
    result=evaluation_memory_admission(profile(idle=300),sample(),2048)
    assert result['reasons']==['evaluation_memory_not_recovered']
    assert result['recovered_samples']==0


@pytest.mark.parametrize('fault', ['missing_peak','few_idle','short_idle','gap','nan','negative','active_tail'])
def test_insufficient_or_incomplete_resource_qualification_blocks_soak(fault):
    rows=profile()
    if fault=='missing_peak':
        for row in rows:row['active_evaluation_trials']=0
    if fault=='few_idle':rows.pop()
    if fault=='short_idle':rows[-1]['monotonic_seconds']=140
    if fault=='gap':rows[-1]['monotonic_seconds']=300
    if fault=='nan':rows[1]['resources']['evaluation_rss_mib']=float('nan')
    if fault=='negative':rows[1]['resources']['evaluation_rss_mib']=-1
    if fault=='active_tail':rows[-1]['active_evaluation_trials']=1
    assert not evaluation_memory_admission(rows,sample(),2048)['passed']


@pytest.mark.parametrize('limit', [None,False,-1,float('nan'),float('inf')])
def test_invalid_budget_is_not_admitted(limit):
    result=evaluation_memory_admission(profile(),sample(),limit)
    assert not result['passed'] and result['reasons']==['evaluation_memory_budget_invalid']


def test_budget_is_capped_by_physical_host_memory():
    baseline=sample();baseline['resources']['host_memory']['physical_memory_mib']=4096
    result=evaluation_memory_admission(profile(),baseline,2048)
    assert 'evaluation_memory_host_budget_exceeded' in result['reasons']


def test_idle_growth_stops_even_below_the_active_rss_limit():
    guard=Guard(sample(),max_evaluation_rss_mib=2048)
    for stamp in range(0,301,30):
        row=sample(stamp);row['active_evaluation_trials']=0;row['resources']['evaluation_rss_mib']=300
        reason=guard.assess(row)
        if stamp<300:assert reason is None
    assert reason=='evaluation_idle_memory_growth'


def test_active_calls_reset_idle_recovery_window_but_not_hard_limits():
    guard=Guard(sample(),max_evaluation_rss_mib=2048)
    for stamp in range(0,601,30):
        row=sample(stamp);row['active_evaluation_trials']=int(stamp==270);row['resources']['evaluation_rss_mib']=300
        reason=guard.assess(row)
        if stamp<600:assert reason is None
    assert reason=='evaluation_idle_memory_growth'
    guard=Guard(sample(),max_evaluation_rss_mib=2048)
    for stamp in (0,30,60):
        row=sample(stamp);row['active_evaluation_trials']=1;row['resources']['evaluation_rss_mib']=2200
        reason=guard.assess(row)
    assert reason=='evaluation_memory_limit'
    row=sample(90);row['resources']['host_memory']['pressure']='critical'
    assert guard.assess(row)=='host_memory_critical'

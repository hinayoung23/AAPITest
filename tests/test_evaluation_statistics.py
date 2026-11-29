from iatest.evaluation.statistics import paired_comparison


def rows(n, passed):
 return [{'case_id': str(i), 'target_id': 'target', 'repeat_index': 1, 'quality_verdict': 'passed' if passed else 'failed', 'metrics': {}} for i in range(n)]


def test_family_resampling_and_small_sample_limits():
 cases=[{'id':str(i),'family_id':str(i),'weight':1} for i in range(30)]
 a=paired_comparison(rows(30,False),rows(30,True),cases)
 assert a['confidence_interval']['lower_percentage_points']==a['confidence_interval']['upper_percentage_points']==100
 small=paired_comparison(rows(2,False),rows(2,True),cases[:2])
 assert small['confidence_interval'] is None and small['inference']=='descriptive_only'


def test_unknown_pairs_are_not_removed_for_significance():
 cases=[{'id':str(i),'family_id':str(i),'weight':1} for i in range(30)]
 first=rows(30,False); second=rows(30,True);second[0]['quality_verdict']='inconclusive'
 result=paired_comparison(first,second,cases)
 assert result['confidence_interval'] is None and result['success_delta_percentage_points'] is None
 assert result['paired_cases'][0]['unknown_pairs']==1

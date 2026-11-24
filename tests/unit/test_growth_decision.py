from veriarbor.capability import growth_decision


def test_fixation_is_not_a_reward_and_refinement_is_not_depth():
    fact={'scope':[{'fact':'CSV minutes are nonnegative integers','source':'ST-01:v1'}]}
    first=growth_decision(aspect='meaning',operation='refine',refinement=fact)
    repeat=growth_decision(aspect='meaning',operation='refine',refinement=fact,prior_refinement=fact)
    assert first['allowed'] and first['semantic_information_status']=='UNVERIFIED'
    assert repeat['semantic_information_status']=='NO_NEW_FACTS'
    assert first['result_contribution'] is None
    assert not growth_decision(aspect='meaning',operation='replace')['allowed']
    assert not growth_decision(aspect='implementation',operation='replace',hard_constraints=False)['allowed']
    assert growth_decision(aspect='implementation',operation='replace')['allowed']
    assert not growth_decision(aspect='behavior',operation='replace')['allowed']
    assert not growth_decision(aspect='implementation',operation='explore',conflicts=['same output'])['executable']

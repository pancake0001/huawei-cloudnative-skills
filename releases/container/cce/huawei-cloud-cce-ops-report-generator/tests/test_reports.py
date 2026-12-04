import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
from huawei_cloud import ops_report_generator as report, cce_cost_optimization as cost


def test_failed_collectors_do_not_look_healthy():
    daily = report._daily_summary({'success': False, 'error': 'not available'})
    cost = report._cost_summary({'success': False})
    assert daily['status'] == 'unknown' and daily['has_anomaly'] is None
    assert report._daily_risk(daily) == 'medium'
    assert cost['oversized_requests'] is None and report._cost_risk(cost) == 'medium'
    assert report._capacity_risk({}) == 'medium'


@pytest.mark.parametrize('report_type', ['weekly', 'monthly', 'sla', 'capacity', 'stability'])
def test_report_formats_and_failed_source_are_reported(tmp_path, report_type):
    ok = {'success': True}
    with patch.object(report.kubectl_cce, 'resolve_cluster', return_value='cluster'), \
         patch.object(report.cce_auto_inspection, 'cce_auto_inspection', return_value={'success': False, 'error': 'inspection failed'}), \
         patch.object(report.cce_capacity_trend, 'analyze_cce_capacity_trend', return_value=ok), \
         patch.object(report.cce_availability_risk, 'scan_cce_availability_risk', return_value=ok), \
         patch.object(report.cce_cost_optimization, 'analyze_cce_cost_optimization', return_value=ok):
        result = report.generate_ops_report('region', 'cluster', report_type=report_type, output_dir=str(tmp_path), oncall_summary='test', include_raw=True)
    assert result['success'] and result['summary']['daily_cluster_inspector']['status'] == 'unknown'
    assert any('inspection failed' in gap for gap in result['data_gaps'])
    for key in ('summary', 'report', 'report_html', 'raw'):
        assert Path(result['files'][key]).is_file()
    assert json.loads(Path(result['files']['summary']).read_text())['report']['type'] == report_type


def test_invalid_report_type_stops_before_collection():
    with patch.object(report.cce_auto_inspection, 'cce_auto_inspection') as collect:
        result = report.generate_ops_report('region', 'cluster', report_type='invalid')
    assert not result['success'] and 'invalid report_type' in result['error']
    collect.assert_not_called()


def test_invalid_cluster_stops_before_collection():
    with patch.object(report.kubectl_cce, 'resolve_cluster', side_effect=ValueError('invalid cluster')), \
         patch.object(report.cce_auto_inspection, 'cce_auto_inspection') as collect:
        result = report.generate_ops_report('region', 'bad-cluster')
    assert not result['success'] and result['error'] == 'invalid cluster'
    collect.assert_not_called()


def test_short_series_does_not_claim_weekly_coverage():
    series = {'time_series': [[0, '10'], [60, '12'], [120, '9']]}
    response = {'success': True, 'metrics': {'cpu_top_n': [series], 'memory_top_n': [series]}}
    assert not cost._window_has_coverage(response, 168)
    long_series = {'time_series': [[0, '10'], [3600, '12'], [7200, '9']]}
    response['metrics'] = {'cpu_top_n': [long_series], 'memory_top_n': [long_series]}
    assert cost._window_has_coverage(response, 1)
    summary = report._cost_summary({'success': True, 'observation_coverage': {'7d': False}, 'request_observation_coverage': {'7d': False}})
    assert summary['oversized_requests'] is None and report._cost_risk(summary) == 'medium'

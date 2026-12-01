import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))

from huawei_cloud import cce_capacity_trend as trend
from huawei_cloud import cce_metrics, cce_hpa, kubectl_cce


def test_single_sample_cannot_predict_a_trend():
    stats = trend._series_stats([{'timestamp': 0, 'cpu_avg_percent': 42}], 'cpu_avg_percent')
    assert trend._trend_direction(stats) == 'unknown'
    assert trend._bottleneck_prediction(stats, 80)['status'] == 'unknown'


def test_short_observation_cannot_predict_a_bottleneck():
    rows = [{'timestamp': t, 'cpu_avg_percent': value} for t, value in ((0, 2), (60, 3), (120, 4))]
    stats = trend._series_stats(rows, 'cpu_avg_percent')
    assert trend._trend_direction(stats) == 'unknown'
    assert trend._bottleneck_prediction(stats, 80)['status'] == 'unknown'
    stats['latest_percent'] = 85
    assert trend._bottleneck_prediction(stats, 80)['status'] == 'at_or_above_threshold'


def test_simulation_requires_cpu_and_memory():
    rows = [{'timestamp': 0, 'time_utc': 'now', 'cpu_avg_percent': 10, 'memory_avg_percent': None}]
    result = trend._simulate_node_capacity(rows, 4, 1, 10, 60, 70, 15)
    assert result['status'] == 'insufficient_data'
    assert result['avg_recommended_nodes'] is None


def test_simulation_uses_the_stricter_resource():
    rows = [{'timestamp': 0, 'time_utc': 'now', 'cpu_avg_percent': 30, 'memory_avg_percent': 70}]
    result = trend._simulate_node_capacity(rows, 4, 1, 10, 60, 70, 0)
    assert result['max_recommended_nodes'] == 4


def test_analysis_propagates_step_and_metric_gaps(tmp_path):
    metrics = {'success': True, 'metrics': {}, 'data_gaps': ['cpu: no matching time series']}
    ok = {'success': True}
    with patch.object(trend.cce, 'list_cce_clusters', return_value={**ok, 'clusters': []}), \
         patch.object(trend.kubectl_cce, 'get_nodes', return_value={**ok, 'nodes': []}), \
         patch.object(trend.cce, 'list_cce_node_pools', return_value={**ok, 'nodepools': []}), \
         patch.object(trend.kubectl_cce, 'get_deployments', return_value={**ok, 'deployments': []}), \
         patch.object(trend.kubectl_cce, 'get_hpas', return_value={**ok, 'hpas': []}), \
         patch.object(trend.cce_diagnosis, 'get_aom_instance', return_value=ok), \
         patch.object(trend.cce_metrics, 'get_cce_node_metrics_topN', return_value=metrics) as query:
        result = trend.analyze_cce_capacity_trend('region', 'cluster', hours=1, step_seconds=300, output_dir=str(tmp_path))
    assert query.call_args.kwargs['step_seconds'] == 300
    assert 'node_metrics: cpu: no matching time series' in result['data_gaps']
    assert result['simulation']['status'] == 'insufficient_data'
    assert Path(result['files']['summary']).is_file()


def test_node_metric_errors_are_reported_and_step_is_forwarded():
    missing = {'success': False, 'error': 'AOM unavailable'}
    with patch.object(cce_metrics, 'get_credentials_with_region', return_value=('ak', 'sk', 'project')), \
         patch.object(cce_metrics.cce, 'list_cce_clusters', return_value={'success': True, 'clusters': []}), \
         patch('huawei_cloud.kubectl_cce.get_nodes', return_value={'success': True, 'nodes': []}), \
         patch.object(cce_metrics.cce, 'list_cce_cluster_nodes', return_value={'success': True, 'nodes': []}), \
         patch('huawei_cloud.cce_diagnosis.get_aom_instance', return_value={'success': True, 'aom_instance_id': 'aom'}), \
         patch.object(cce_metrics.aom, 'get_aom_prom_metrics_http', return_value=missing) as query:
        result = cce_metrics.get_cce_node_metrics_topN('region', 'cluster', step_seconds=300)
    assert len(result['data_gaps']) == 3
    assert all(call.kwargs['step'] == 300 for call in query.call_args_list)


def test_kubectl_command_is_scoped_and_contains_project():
    from subprocess import CompletedProcess
    with patch.object(kubectl_cce, 'get_credentials_with_region', return_value=('ak', 'sk', 'project')), \
         patch.object(kubectl_cce.subprocess, 'run', return_value=CompletedProcess([], 0, '{"items":[]}', '')) as execute:
        assert kubectl_cce.get_deployments('region', 'cluster', namespace='default')['success']
    command = execute.call_args.args[0]
    assert command[:2] == ['kubectl', 'cce']
    assert '--project-id' in command and 'project' in command
    assert '--raw' in command and '/namespaces/default/deployments?limit=200' in command[-1]
    assert '-A' not in command and '--all-namespaces' not in command
    assert execute.call_args.kwargs['env']['HW_ACCESS_KEY'] == 'ak'


def test_hpa_confirmation_uses_kubectl_and_preview_does_not():
    args = ('region', 'cluster', 'app', 'default', 1, 3)
    with patch.object(kubectl_cce, 'run', return_value={'metadata': {'name': 'app-hpa'}}) as execute, \
         patch.object(kubectl_cce, 'get_hpas', return_value={'success': True, 'hpas': []}):
        preview = cce_hpa.configure_cce_hpa(*args)
        execute.assert_not_called()
        assert preview['requires_confirmation']
        result = cce_hpa.configure_cce_hpa(*args, confirm=True)
    assert result['success'] and result['operation'] == 'create'
    assert execute.call_args.args[5][:3] == ['apply', '-f', '-']


def test_all_namespaces_are_queried_individually():
    def fake_run(region, cluster, ak, sk, project, args, document=None):
        if args[-1].startswith('/api/v1/namespaces?'):
            return {'items': [{'metadata': {'name': 'a'}}, {'metadata': {'name': 'b'}}]}
        assert '-A' not in args and '--all-namespaces' not in args
        namespace = args[-1].split('/namespaces/')[1].split('/')[0]
        return {'items': [{'metadata': {'name': 'app', 'namespace': namespace}, 'spec': {'replicas': 1}}]}
    with patch.object(kubectl_cce, 'run', side_effect=fake_run):
        result = kubectl_cce.get_deployments('region', 'cluster')
    assert result['success'] and {d['namespace'] for d in result['deployments']} == {'a', 'b'}


def test_invalid_kubernetes_list_does_not_look_empty():
    with patch.object(kubectl_cce, 'run', return_value={'error': 'bad'}):
        result = kubectl_cce.get_nodes('region', 'cluster')
    assert not result['success'] and 'invalid Kubernetes list' in result['error']


def test_kubernetes_list_consumes_continuation_tokens():
    pages = [{'metadata': {'continue': 'next token'}, 'items': [{'metadata': {'name': 'one'}}]},
             {'metadata': {}, 'items': [{'metadata': {'name': 'two'}}]}]
    with patch.object(kubectl_cce, 'run', side_effect=pages) as execute:
        result = kubectl_cce.get_nodes('region', 'cluster')
    assert result['success'] and result['count'] == 2
    assert 'continue=next+token' in execute.call_args_list[1].args[5][-1]

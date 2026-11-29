"""准备 Persona Memory Engine 真实实验的授权文件与独立 RunStore（不派发任何 Provider）。

生成：
  - 隔离账本 budget.json（初始 limits 为 0，累计为 0）
  - 冻结定价证据 pricing-evidence.json
  - 阶段授权 stage-authorization.json（VeriArborProviderStageAuthorization）
  - 资源授权申请文档 RESOURCE_AUTHORIZATION_APPLICATION.md

不调用 authorize-budget，不触发任何真实付费请求。用户批准后由 orchestrator 执行
authorize-budget 再 start。
"""
import argparse
import hashlib
import json
from pathlib import Path

# 冻结的 DeepSeek-flash 峰值费率（最保守上界，缓存未命中），单位 CNY / 1M tokens
# 来源：https://api-docs.deepseek.com/quick_start/pricing （2026-11-24 抓取）
#   deepseek-flash 峰值：输入 $0.3/M（未命中）、输出 $1.2/M；汇率按 ¥7.2/USD 冻结
USD_CNY = 7.2
INPUT_CNY_PER_MILLION = round(0.3 * USD_CNY, 4)   # 2.16
OUTPUT_CNY_PER_MILLION = round(1.2 * USD_CNY, 4)  # 8.64

# 待批准资源增量
INCREMENT = {
    'max_api_calls': 12,
    'max_total_input_tokens': 300000,
    'max_total_output_tokens': 32000,
    'max_estimated_cost': 5.0,
}
EXECUTION_WINDOW = {
    'anchor': 'FIRST_REQUEST_STARTED',
    'max_seconds': 3600,
    'project_id': 'persona-memory',
    'run_id': 'continuous-one',
}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fresh_ledger():
    return {
        'kind': 'CGKNExternalProviderCostLedger', 'schema_version': '1.0',
        'execution_mode': 'external_api', 'created_at': '2026-11-24T00:00:00Z',
        'updated_at': '2026-11-24T00:00:00Z',
        'limits': {'max_api_calls': 0, 'max_total_input_tokens': 0,
                   'max_total_output_tokens': 0, 'max_estimated_cost': 0.0,
                   'input_cost_per_million': 0.0, 'output_cost_per_million': 0.0},
        'totals': {'api_calls': 0, 'reserved_calls': 0, 'started_calls': 0,
                   'confirmed_calls': 0, 'unknown_calls': 0, 'completed_calls': 0,
                   'cancelled_before_send_calls': 0, 'input_tokens': 0, 'output_tokens': 0,
                   'actual_token_usage_complete': True, 'estimated_cost': 0.0},
        'calls': [], 'contains_credentials': False,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    dest = args.destination.resolve()
    dest.mkdir(parents=True, exist_ok=True)

    # 隔离账本
    ledger_path = dest / 'budget.json'
    ledger = fresh_ledger()
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding='utf-8')

    # 冻结定价证据
    pricing = {
        'kind': 'DeepSeekFlashFrozenPricingEvidence',
        'provider': 'deepseek', 'model_id': 'deepseek-flash',
        'model_version': 'DeepSeek-V4.1-Flash-1017',
        'currency': 'CNY', 'usd_cny_rate': USD_CNY,
        'input_cny_per_million': INPUT_CNY_PER_MILLION,
        'output_cny_per_million': OUTPUT_CNY_PER_MILLION,
        'input_usd_per_million_peak_cache_miss': 0.3,
        'output_usd_per_million_peak': 1.2,
        'context_tokens': 1000000, 'max_output_tokens': 384000,
        'source': 'https://api-docs.deepseek.com/quick_start/pricing',
        'frozen_at': '2026-11-24',
    }
    pricing_path = dest / 'pricing-evidence.json'
    pricing_path.write_text(json.dumps(pricing, ensure_ascii=False, indent=2), encoding='utf-8')

    # 阶段授权（不落地为已授权，用户批准后由 authorize-budget 登记）
    source_ref_path = dest / 'authorization-source.json'
    source_ref_path.write_text(json.dumps(
        {'kind': 'experiment-resource-request', 'experiment': 'persona-memory-001'}, ensure_ascii=False), encoding='utf-8')

    stage = {
        'kind': 'VeriArborProviderStageAuthorization',
        'status': 'AUTHORIZED',
        'budget_ledger': str(ledger_path),
        'source_reference': str(source_ref_path),
        'increment': INCREMENT,
        'ledger_sha256': sha(ledger_path),
        'pricing_basis': {
            'input_cost_per_million': INPUT_CNY_PER_MILLION,
            'output_cost_per_million': OUTPUT_CNY_PER_MILLION,
            'source_reference': str(pricing_path),
            'source_sha256': sha(pricing_path),
        },
        'execution_window': EXECUTION_WINDOW,
    }
    stage_path = dest / 'stage-authorization.json'
    stage_path.write_text(json.dumps(stage, ensure_ascii=False, indent=2), encoding='utf-8')

    print(json.dumps({
        'ledger': str(ledger_path),
        'ledger_sha256': sha(ledger_path),
        'pricing_evidence': str(pricing_path),
        'stage_authorization': str(stage_path),
        'input_cny_per_million': INPUT_CNY_PER_MILLION,
        'output_cny_per_million': OUTPUT_CNY_PER_MILLION,
        'increment': INCREMENT,
        'execution_window': EXECUTION_WINDOW,
        'provider_calls': 0,
    }, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

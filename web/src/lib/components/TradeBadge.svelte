<script lang="ts">
	import type { Transaction } from '#lib/api/types.js';
	import { tradeLabel } from '#lib/format.js';

	let { txn }: { txn: Transaction } = $props();

	const tone = $derived(
		txn.trade_type === 'open_market_buy'
			? 'bg-buy/15 text-buy'
			: txn.trade_type === 'open_market_sell'
				? 'bg-sell/15 text-sell'
				: 'bg-muted text-muted-foreground'
	);
	const title = $derived(
		[
			txn.txn_code ? `SEC code ${txn.txn_code}` : 'Holding, no transaction',
			txn.is_derivative ? 'derivative' : null,
			txn.security_title
		]
			.filter(Boolean)
			.join(' · ')
	);
</script>

<span class="inline-flex items-center gap-1">
	<span class="rounded px-1.5 py-0.5 text-xs font-medium {tone}" {title}>
		{tradeLabel(txn.trade_type)}{txn.is_derivative ? '*' : ''}
	</span>
	{#if txn.is_10b5_1}
		<span
			class="rounded border px-1 text-[10px] leading-4 text-muted-foreground"
			title="Made under a Rule 10b5-1 trading plan (found in the {txn.plan_basis ?? 'filing'})"
		>
			10b5-1
		</span>
	{/if}
</span>

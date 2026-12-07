<script lang="ts">
	/** Compact transaction filters for company and insider pages. */
	import type { FeedQuery, TradeType } from '#lib/api/types.js';

	let { query, onChange }: { query: FeedQuery; onChange: (next: FeedQuery) => void } = $props();

	const PRESETS: Record<string, TradeType[]> = {
		all: [],
		market: ['open_market_buy', 'open_market_sell'],
		buys: ['open_market_buy'],
		sells: ['open_market_sell']
	};

	const preset = $derived(
		Object.entries(PRESETS).find(
			([, types]) =>
				types.length === (query.trade_type?.length ?? 0) &&
				types.every((t) => query.trade_type?.includes(t))
		)?.[0] ?? 'all'
	);
</script>

<div class="flex flex-wrap items-center gap-3 text-sm">
	<select
		aria-label="Transactions"
		class="h-8 rounded-md border bg-background px-2 outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
		value={preset}
		onchange={(e) => onChange({ ...query, trade_type: PRESETS[e.currentTarget.value] })}
	>
		<option value="all">All transactions</option>
		<option value="market">Open-market buys and sells</option>
		<option value="buys">Open-market buys</option>
		<option value="sells">Open-market sells</option>
	</select>
	<label class="flex items-center gap-1.5">
		<input
			type="checkbox"
			checked={query.exclude_planned ?? false}
			onchange={(e) => onChange({ ...query, exclude_planned: e.currentTarget.checked })}
		/>
		Leave out 10b5-1 plan trades
	</label>
	<label class="flex items-center gap-1.5">
		<input
			type="checkbox"
			checked={query.holdings ?? false}
			onchange={(e) => onChange({ ...query, holdings: e.currentTarget.checked })}
		/>
		Include holdings
	</label>
</div>

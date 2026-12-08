<script lang="ts">
	/** Screeners (UI-7): the 13F consensus (AN-3), insider clusters (AN-1) and the largest
	 * Congress trades. */
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import ConsensusScreener from '#lib/components/ConsensusScreener.svelte';
	import Disclaimer from '#lib/components/Disclaimer.svelte';
	import Freshness from '#lib/components/Freshness.svelte';
	import InsiderClusters from '#lib/components/InsiderClusters.svelte';
	import CongressTrades from '#lib/components/congress/CongressTrades.svelte';
	import type { TradeFilters } from '#lib/congress.js';

	type Screener = '13f' | 'clusters' | 'congress';
	const SCREENERS: { value: Screener; label: string }[] = [
		{ value: '13f', label: '13F consensus' },
		{ value: 'clusters', label: 'Insider clusters' },
		{ value: 'congress', label: 'Largest Congress trades' }
	];

	const screener = $derived<Screener>(
		SCREENERS.find((s) => s.value === page.url.searchParams.get('screener'))?.value ?? '13f'
	);

	/** The last 90 days of reports, by default. */
	function daysAgo(days: number): string {
		return new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10);
	}
	let congressFilters = $state<TradeFilters>({ since: daysAgo(90), txn_type: 'purchase' });

	function choose(value: Screener) {
		void goto(value === '13f' ? '/screeners' : `/screeners?screener=${value}`, { replace: true });
	}

	const tab =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted aria-selected:bg-muted aria-selected:font-medium';
</script>

<svelte:head><title>Screeners · carney</title></svelte:head>

<div class="space-y-6">
	<header class="space-y-2">
		<h1 class="text-2xl font-semibold tracking-tight">Screeners</h1>
		<div class="flex flex-wrap gap-2" role="tablist" aria-label="Screener">
			{#each SCREENERS as s (s.value)}
				<button
					type="button"
					role="tab"
					class={tab}
					aria-selected={screener === s.value}
					onclick={() => choose(s.value)}
				>
					{s.label}
				</button>
			{/each}
		</div>
		{#if screener === '13f'}
			<p class="text-sm text-muted-foreground">
				What institutional managers held, bought and sold most in a quarter, from their 13F holdings
				reports.
			</p>
			<Freshness source="sec-13f" noun="13F filings" />
		{:else if screener === 'congress'}
			<p class="text-sm text-muted-foreground">
				Members' largest reported trades, by the top of the reported range (an open-ended “over $X”
				ranks above a closed range starting at X). Reported since the date chosen; purchases by
				default.
			</p>
			<Freshness source="congress-house" noun="House reports" />
		{:else}
			<p class="text-sm text-muted-foreground">
				Companies where several insiders bought in the open market within a few weeks, or the CEO or
				CFO bought a lot. Trades under 10b5-1 plans and owners who are only 10% holders don't count
				unless you include them.
			</p>
			<Freshness />
		{/if}
		<p class="text-xs text-muted-foreground">
			Activist stakes and Form 144 screeners come in later phases.
		</p>
		<Disclaimer />
	</header>

	{#if screener === '13f'}
		<ConsensusScreener />
	{:else if screener === 'congress'}
		<CongressTrades bind:filters={congressFilters} sort="amount" showMember wide />
	{:else}
		<InsiderClusters />
	{/if}
</div>

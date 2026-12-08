<script lang="ts">
	/** Screeners (UI-7): the 13F consensus (AN-3) and insider clusters (AN-1). */
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import ConsensusScreener from '#lib/components/ConsensusScreener.svelte';
	import Disclaimer from '#lib/components/Disclaimer.svelte';
	import Freshness from '#lib/components/Freshness.svelte';
	import InsiderClusters from '#lib/components/InsiderClusters.svelte';

	type Screener = '13f' | 'clusters';
	const SCREENERS: { value: Screener; label: string }[] = [
		{ value: '13f', label: '13F consensus' },
		{ value: 'clusters', label: 'Insider clusters' }
	];

	const screener = $derived<Screener>(
		page.url.searchParams.get('screener') === 'clusters' ? 'clusters' : '13f'
	);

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
		{:else}
			<p class="text-sm text-muted-foreground">
				Companies where several insiders bought in the open market within a few weeks, or the CEO or
				CFO bought a lot. Trades under 10b5-1 plans and owners who are only 10% holders don't count
				unless you include them.
			</p>
			<Freshness />
		{/if}
		<p class="text-xs text-muted-foreground">
			Activist stakes, Congress trades and Form 144 screeners come in later phases.
		</p>
		<Disclaimer />
	</header>

	{#if screener === '13f'}
		<ConsensusScreener />
	{:else}
		<InsiderClusters />
	{/if}
</div>

<script lang="ts">
	/** Screeners (UI-7): the 13F consensus (AN-3), insider clusters (AN-1), the largest Congress
	 * trades, new activist stakes and Form 144 notices with no Form 4 sale yet. */
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import ConsensusScreener from '#lib/components/ConsensusScreener.svelte';
	import Disclaimer from '#lib/components/Disclaimer.svelte';
	import Freshness from '#lib/components/Freshness.svelte';
	import InsiderClusters from '#lib/components/InsiderClusters.svelte';
	import NoticesTable from '#lib/components/NoticesTable.svelte';
	import StakesTable from '#lib/components/StakesTable.svelte';
	import CongressTrades from '#lib/components/congress/CongressTrades.svelte';
	import type { TradeFilters } from '#lib/congress.js';
	import type { NoticeFilters } from '#lib/notices.js';
	import type { StakeFilters } from '#lib/stakes.js';

	type Screener = '13f' | 'clusters' | 'congress' | 'activist' | 'form144';
	const SCREENERS: { value: Screener; label: string }[] = [
		{ value: '13f', label: '13F consensus' },
		{ value: 'clusters', label: 'Insider clusters' },
		{ value: 'congress', label: 'Largest Congress trades' },
		{ value: 'activist', label: 'New activist stakes' },
		{ value: 'form144', label: 'Form 144s with no Form 4 yet' }
	];

	const screener = $derived<Screener>(
		SCREENERS.find((s) => s.value === page.url.searchParams.get('screener'))?.value ?? '13f'
	);

	/** The last 90 days of reports, by default. */
	function daysAgo(days: number): string {
		return new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10);
	}
	let congressFilters = $state<TradeFilters>({ since: daysAgo(90), txn_type: 'purchase' });
	let activistFilters = $state<StakeFilters>({ since: daysAgo(90), kind: 'activist' });
	let noticeFilters = $state<NoticeFilters>({
		since: daysAgo(90),
		status: 'open',
		min_age_days: 5
	});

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
		{:else if screener === 'activist'}
			<p class="text-sm text-muted-foreground">
				Holders who newly filed a Schedule 13D, or switched from a passive 13G to a 13D: they own 5%
				or more and may seek to influence control. With the start of each filing's purpose (Item 4).
				Filed in the last 90 days by default.
			</p>
			<Freshness source="sec-13dg" noun="13D/G filings" />
		{:else if screener === 'form144'}
			<p class="text-sm text-muted-foreground">
				Affiliates who filed a Form 144 notice of a proposed sale, but whose Form 4s show no
				matching open-market sale yet, though a Form 4 is due two business days after a sale.
				Largest first; filed 5 or more days ago in the last 90 days by default. The sale may still
				come, be made another way (a gift, a private sale), or not happen.
			</p>
			<Freshness source="sec-144" noun="Form 144 notices" />
		{:else}
			<p class="text-sm text-muted-foreground">
				Companies where several insiders bought in the open market within a few weeks, or the CEO or
				CFO bought a lot. Trades under 10b5-1 plans and owners who are only 10% holders don't count
				unless you include them.
			</p>
			<Freshness />
		{/if}
		<Disclaimer />
	</header>

	{#if screener === '13f'}
		<ConsensusScreener />
	{:else if screener === 'congress'}
		<CongressTrades bind:filters={congressFilters} sort="amount" showMember wide />
	{:else if screener === 'activist'}
		<StakesTable bind:filters={activistFilters} wide showPurpose />
	{:else if screener === 'form144'}
		<NoticesTable bind:filters={noticeFilters} sort="value" wide />
	{:else}
		<InsiderClusters />
	{/if}
</div>

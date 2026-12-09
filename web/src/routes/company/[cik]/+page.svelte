<script lang="ts">
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type {
		ActivityWindow,
		FeedQuery,
		FeedSort,
		SortOrder,
		IssuerDetail
	} from '#lib/api/types.js';
	import Freshness from '#lib/components/Freshness.svelte';
	import CongressTrades from '#lib/components/congress/CongressTrades.svelte';
	import InstitutionalOwnership from '#lib/components/InstitutionalOwnership.svelte';
	import PriceChart from '#lib/components/PriceChart.svelte';
	import QuickFilters from '#lib/components/QuickFilters.svelte';
	import RelationshipsTable from '#lib/components/RelationshipsTable.svelte';
	import NoticesTable from '#lib/components/NoticesTable.svelte';
	import StakesTable from '#lib/components/StakesTable.svelte';
	import type { StakeFilters } from '#lib/stakes.js';
	import TransactionsTable from '#lib/components/TransactionsTable.svelte';
	import { day, money, moneyExact } from '#lib/format.js';

	let detail = $state<IssuerDetail | null>(null);
	let error = $state('');
	let filters = $state<FeedQuery>({});
	let holderFilters = $state<StakeFilters>({ latest: true });

	$effect(() => {
		const cik = page.params.cik ?? '';
		detail = null;
		error = '';
		filters = {};
		holderFilters = { latest: true };
		api
			.GET('/api/issuers/{cik}', { params: { path: { cik } } })
			.then(unwrap)
			.then((found) => (detail = found))
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)));
	});

	const query = $derived<FeedQuery>(detail ? { ...filters, issuer_id: detail.id } : {});
	const formerTickers = $derived(
		detail ? detail.tickers.filter((t) => t.ticker !== detail?.ticker) : []
	);
</script>

<svelte:head>
	<title>{detail ? `${detail.ticker ?? detail.name} · ` : ''}carney</title>
</svelte:head>

{#snippet activity(w: ActivityWindow)}
	<div class="rounded-lg border p-3">
		<h3 class="text-xs font-medium text-muted-foreground">Last {w.days} days</h3>
		<dl class="mt-2 grid grid-cols-2 gap-2 text-sm">
			<div>
				<dt class="text-xs text-muted-foreground">Open-market buys</dt>
				<dd class="tabular text-lg font-semibold text-buy" title={moneyExact(w.buys.value)}>
					{w.buys.trades ? money(w.buys.value) : '—'}
				</dd>
				<dd class="text-xs text-muted-foreground">
					{w.buys.trades} trades · {w.buyers} insider{w.buyers === 1 ? '' : 's'}
				</dd>
			</div>
			<div>
				<dt class="text-xs text-muted-foreground">Open-market sells</dt>
				<dd class="tabular text-lg font-semibold text-sell" title={moneyExact(w.sells.value)}>
					{w.sells.trades ? money(w.sells.value) : '—'}
				</dd>
				<dd class="text-xs text-muted-foreground">
					{w.sells.trades} trades · {w.sellers} insider{w.sellers === 1 ? '' : 's'}
					{#if w.sells.planned}· {w.sells.planned} planned{/if}
				</dd>
			</div>
		</dl>
	</div>
{/snippet}

{#if error}
	<p class="text-sm text-destructive" role="alert">
		{error.startsWith('404') ? `No company with CIK ${page.params.cik} is loaded.` : error}
	</p>
{:else if !detail}
	<p class="text-sm text-muted-foreground">Loading…</p>
{:else}
	<div class="space-y-8">
		<header class="space-y-1">
			<div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
				<h1 class="text-2xl font-semibold tracking-tight">{detail.name}</h1>
				{#if detail.ticker}<span class="text-lg text-muted-foreground">{detail.ticker}</span>{/if}
			</div>
			<p class="text-sm text-muted-foreground">
				CIK {detail.cik}
				{#if detail.sic_description}· {detail.sic_description}{/if}
				{#if formerTickers.length}
					· formerly {formerTickers.map((t) => t.ticker).join(', ')}
				{/if}
				·
				<a href={detail.sec_url} target="_blank" rel="noopener noreferrer" class="underline">
					filings on EDGAR ↗
				</a>
			</p>
			<Freshness />
			{#if detail.latest_public_date}
				<p class="text-xs text-muted-foreground">
					Latest insider filing for this company: {day(detail.latest_public_date)}
				</p>
			{/if}
		</header>

		<section class="grid gap-3 sm:grid-cols-2">
			{#each detail.activity as window (window.days)}
				{@render activity(window)}
			{/each}
		</section>

		<section class="space-y-2">
			<div class="flex flex-wrap items-baseline justify-between gap-2">
				<h2 class="text-lg font-semibold">Price and disclosures</h2>
				<Freshness source="prices" noun="Prices" />
			</div>
			<PriceChart cik={detail.cik} />
		</section>

		<section class="space-y-3">
			<h2 class="text-lg font-semibold">Insiders</h2>
			<RelationshipsTable
				rows={detail.insiders}
				show="insider"
				filename="carney-{detail.ticker ?? detail.cik}-insiders.csv"
			/>
		</section>

		<section class="space-y-3">
			<div class="flex flex-wrap items-baseline justify-between gap-2">
				<h2 class="text-lg font-semibold">5% holders (13D and 13G)</h2>
				<Freshness source="sec-13dg" noun="13D/G filings" />
			</div>
			<p class="text-sm text-muted-foreground">
				Each holder's latest Schedule 13D or 13G about this company, largest first. A 13D means the
				holder may seek to influence control; a 13G is passive. Stakes marked ≈ come from older text
				filings and were only partly read.
			</p>
			{#key detail.cik}
				<StakesTable
					issuer={detail.cik}
					bind:filters={holderFilters}
					sort="percent"
					showIssuer={false}
					pageSize={25}
					empty="No 13D or 13G filings about this company are loaded"
				/>
			{/key}
		</section>

		<section class="space-y-3">
			<div class="flex flex-wrap items-baseline justify-between gap-2">
				<h2 class="text-lg font-semibold">Proposed sales (Form 144)</h2>
				<Freshness source="sec-144" noun="Form 144 notices" />
			</div>
			<p class="text-sm text-muted-foreground">
				Notices that an insider or other affiliate means to sell, and whether their Form 4s show the
				sale in the three months after.
			</p>
			{#key detail.cik}
				<NoticesTable
					issuer={detail.cik}
					showIssuer={false}
					pageSize={10}
					empty="No Form 144 notices about this company are loaded"
				/>
			{/key}
		</section>

		<section class="space-y-3">
			<div class="flex flex-wrap items-baseline justify-between gap-2">
				<h2 class="text-lg font-semibold">Institutional ownership (13F)</h2>
				<Freshness source="sec-13f" noun="13F filings" />
			</div>
			{#key detail.cik}
				<InstitutionalOwnership cik={detail.cik} ticker={detail.ticker} />
			{/key}
		</section>

		<section class="space-y-3">
			<h2 class="text-lg font-semibold">Insider transactions</h2>
			<QuickFilters query={filters} onChange={(next: FeedQuery) => (filters = next)} />
			<TransactionsTable
				{query}
				showIssuer={false}
				onSort={(sort: FeedSort, order: SortOrder) => (filters = { ...filters, sort, order })}
			/>
		</section>

		<section class="space-y-3">
			<div class="flex flex-wrap items-baseline justify-between gap-2">
				<h2 class="text-lg font-semibold">Congress trades</h2>
				<Freshness source="congress-house" noun="House reports" />
			</div>
			<p class="text-sm text-muted-foreground">
				Members' trades in this company's securities (options count under their underlying), as
				reported: amounts are ranges, and a trade became public on its report's filing date.
			</p>
			{#key detail.cik}
				<CongressTrades issuer={detail.cik} showMember pageSize={25} />
			{/key}
		</section>
	</div>
{/if}

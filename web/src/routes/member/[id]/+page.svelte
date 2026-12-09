<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type { MemberDetail, MemberHolding, MemberHoldings } from '#lib/api/types.js';
	import ColumnChart from '#lib/components/ColumnChart.svelte';
	import DataTable from '#lib/components/DataTable.svelte';
	import Disclaimer from '#lib/components/Disclaimer.svelte';
	import Freshness from '#lib/components/Freshness.svelte';
	import MemberReturns from '#lib/components/congress/MemberReturns.svelte';
	import CongressTrades from '#lib/components/congress/CongressTrades.svelte';
	import type { Column } from '#lib/components/data-table.js';
	import { ASSET_CLASSES, chamberLabel, seat } from '#lib/congress.js';
	import { day, integer, money, moneyExact, share } from '#lib/format.js';

	let detail = $state<MemberDetail | null>(null);
	let holdings = $state<MemberHoldings | null>(null);
	let error = $state('');

	const ref = $derived(page.params.id ?? '');

	$effect(() => {
		const id = ref;
		detail = null;
		holdings = null;
		error = '';
		api
			.GET('/api/members/{ref}', { params: { path: { ref: id } } })
			.then(unwrap)
			.then((found) => {
				// One address per member: the Bioguide ID when known (a linked filer's id lands here too).
				const canonical = found.politician.bioguide_id ?? String(found.politician.id);
				if (canonical !== id) {
					void goto(`/member/${canonical}`, { replaceState: true });
					return;
				}
				detail = found;
				return api
					.GET('/api/members/{ref}/holdings', { params: { path: { ref: id } } })
					.then(unwrap)
					.then((h) => (holdings = h));
			})
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)));
	});

	const source = $derived(
		detail?.politician.chamber === 'senate' ? 'congress-senate' : 'congress-house'
	);

	/** A held cost range; "and up" when a purchase had no upper bound. */
	function heldRange(h: MemberHolding): string {
		if (h.high === null) return `${money(h.low)} and up`;
		if (h.low === 0) return `up to ${money(h.high)}`;
		if (h.low === h.high) return money(h.low);
		return `${money(h.low)}–${money(h.high)}`;
	}
	function heldExact(h: MemberHolding): string {
		return h.high === null
			? `At least ${moneyExact(h.low)}`
			: `${moneyExact(h.low)} – ${moneyExact(h.high)}`;
	}

	const holdingColumns: Column<MemberHolding>[] = [
		{
			id: 'asset',
			label: 'Asset',
			value: (h) => h.asset_text,
			cell: assetCell,
			csv: (h) => h.asset_text,
			class: 'whitespace-normal'
		},
		{
			id: 'class',
			label: 'Class',
			value: (h) => ASSET_CLASSES[h.asset_class] ?? h.asset_class,
			class: 'hidden sm:table-cell'
		},
		{ id: 'ticker', label: 'Ticker', value: (h) => h.ticker ?? '' },
		{
			id: 'cost',
			label: 'Net cost',
			value: (h) => h.high ?? Number.MAX_SAFE_INTEGER,
			cell: costCell,
			csv: heldExact,
			align: 'right'
		},
		{
			id: 'trades',
			label: 'Buys / sells',
			value: (h) => h.buys + h.sells,
			cell: tradesCell,
			align: 'right',
			class: 'hidden md:table-cell'
		},
		{
			id: 'last',
			label: 'Last trade',
			value: (h) => h.last_txn,
			cell: lastCell,
			class: 'hidden sm:table-cell'
		}
	];
</script>

{#snippet assetCell(h: MemberHolding)}
	<div class="line-clamp-2 min-w-36 sm:min-w-48">
		{#if h.issuer}
			<a href="/company/{h.issuer.cik}" class="hover:underline">{h.asset_text}</a>
		{:else}
			{h.asset_text}
		{/if}
	</div>
{/snippet}
{#snippet costCell(h: MemberHolding)}
	<span class="tabular whitespace-nowrap text-estimate" title={heldExact(h)}>{heldRange(h)}</span>
{/snippet}
{#snippet tradesCell(h: MemberHolding)}
	<span class="tabular">{h.buys} / {h.sells}</span>
{/snippet}
{#snippet lastCell(h: MemberHolding)}
	<span class="tabular whitespace-nowrap">{day(h.last_txn)}</span>
{/snippet}

<svelte:head><title>{detail ? `${detail.politician.name} · ` : ''}carney</title></svelte:head>

{#if error}
	<p class="text-sm text-destructive" role="alert">
		{error.startsWith('404') || error.startsWith('422')
			? `No member of Congress ${ref} is loaded.`
			: error}
	</p>
{:else if !detail}
	<p class="text-sm text-muted-foreground">Loading…</p>
{:else}
	{@const p = detail.politician}
	{@const lag = detail.lag}
	<div class="space-y-8">
		<header class="space-y-1">
			<h1 class="text-2xl font-semibold tracking-tight">
				{p.name}
				{#if seat(p)}<span class="text-lg font-normal text-muted-foreground">({seat(p)})</span>{/if}
			</h1>
			<p class="text-sm text-muted-foreground">
				{#if p.bioguide_id}
					{detail.current ? '' : 'Former '}{chamberLabel(p.chamber)}{p.party ? ` · ${p.party}` : ''}
					· Bioguide {p.bioguide_id}
				{:else}
					Report filer not matched to a member ·
					<a href="/status/congress?tab=filers" class="underline">link to a member</a>
				{/if}
				· {integer(detail.reports)} report{detail.reports === 1 ? '' : 's'}, {integer(
					detail.transactions
				)} trades
				{#if detail.latest_filed}· latest filed {day(detail.latest_filed)}{/if}
			</p>
			<Freshness {source} noun="{p.chamber === 'senate' ? 'Senate' : 'House'} trade reports" />
		</header>

		{#if detail.terms.length || detail.committees.length}
			<section class="grid gap-6 md:grid-cols-2">
				{#if detail.terms.length}
					<div class="space-y-2">
						<h2 class="text-sm font-medium text-muted-foreground">Terms</h2>
						<ul class="space-y-1 text-sm">
							{#each detail.terms as t (`${t.chamber}${t.start}`)}
								<li class="tabular">
									{day(t.start)} – {day(t.end)}:
									{t.chamber === 'senate' ? 'Senate' : 'House'},
									{seat({ ...t, party: t.party ?? null })}
								</li>
							{/each}
						</ul>
					</div>
				{/if}
				{#if detail.committees.length}
					<div class="space-y-2">
						<h2 class="text-sm font-medium text-muted-foreground">
							Committees <span class="font-normal">(current membership only)</span>
						</h2>
						<ul class="space-y-1 text-sm">
							{#each detail.committees as c (c.code)}
								<li>{c.name}{c.title ? ` · ${c.title}` : ''}</li>
							{/each}
						</ul>
					</div>
				{/if}
			</section>
		{/if}

		{#if detail.unparsed.length}
			<section class="space-y-2">
				<h2 class="text-lg font-semibold">Reports not read</h2>
				<p class="max-w-3xl text-sm text-muted-foreground">
					Scanned or unreadable reports with no rows entered yet: their trades are missing from
					everything below.
				</p>
				<ul class="space-y-1 text-sm">
					{#each detail.unparsed as d (d.doc_id)}
						<li>
							<a href="/congress/{d.source}/{d.doc_id}" class="underline">
								{d.source === 'house' ? 'House' : 'Senate'} report {d.doc_id}
							</a>
							<span class="text-muted-foreground">
								· filed {day(d.filed_date)}{d.pages ? ` · ${d.pages} pages` : ''}{d.unparsed_reason
									? ` · ${d.unparsed_reason}`
									: ''}
							</span>
						</li>
					{/each}
				</ul>
			</section>
		{/if}

		<section class="space-y-3" aria-labelledby="lag-heading">
			<h2 id="lag-heading" class="text-lg font-semibold">How late trades are reported</h2>
			{#if lag.count === 0}
				<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
					No trades reported.
				</p>
			{:else}
				<div class="grid gap-6 md:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
					<dl class="grid grid-cols-2 content-start gap-x-4 gap-y-2 text-sm">
						<dt class="text-muted-foreground">Median</dt>
						<dd class="tabular">{lag.median} days</dd>
						<dt class="text-muted-foreground">Average</dt>
						<dd class="tabular">{lag.mean} days</dd>
						<dt class="text-muted-foreground">90% within</dt>
						<dd class="tabular">{lag.p90} days</dd>
						<dt class="text-muted-foreground">Late (over {lag.late_days} days)</dt>
						<dd class="tabular">
							{integer(lag.late)} of {integer(lag.count)}
							<span class="text-muted-foreground">({share(lag.late_share)})</span>
						</dd>
					</dl>
					<ColumnChart
						label="Trades by days from trade to report"
						points={lag.buckets.map((b) => ({ label: `${b.label} days`, value: b.rows }))}
						format={(v: number) => `${integer(v)} trade${v === 1 ? '' : 's'}`}
					/>
				</div>
				<p class="text-xs text-muted-foreground">
					Days from each trade to the filing date of the report that disclosed it. The STOCK Act
					allows {lag.late_days} days from when the member learned of the trade, which can be later than
					the trade itself.
				</p>
			{/if}
		</section>

		<section class="space-y-3" aria-labelledby="trades-heading">
			<h2 id="trades-heading" class="text-lg font-semibold">Trades</h2>
			<p class="max-w-3xl text-xs text-muted-foreground">
				As they stand: rows restated by an amendment, hidden or corrected by hand are replaced.
				Amounts are the ranges reported, not values.
			</p>
			<CongressTrades member={ref} lateDays={lag.late_days} />
		</section>

		<section class="space-y-3" aria-labelledby="holdings-heading">
			<h2 id="holdings-heading" class="text-lg font-semibold">Holdings implied by trades</h2>
			{#if !holdings}
				<p class="text-sm text-muted-foreground">Loading…</p>
			{:else}
				<p class="max-w-3xl text-xs text-muted-foreground">
					Purchases less sales since {day(holdings.since)}, per asset, as a range of cost: a partial
					sale takes away somewhere between its low and high amount. Not market values, and blind to
					anything bought before then (sales of it are left out).
					{integer(holdings.closed)} position{holdings.closed === 1 ? '' : 's'} bought and sold in full
					are not listed.
				</p>
				<DataTable
					rows={holdings.items}
					columns={holdingColumns}
					filename="carney-member-{ref}-implied-holdings.csv"
					limit={25}
					empty="No open positions implied by the trades."
				/>
			{/if}
		</section>

		<MemberReturns member={ref} />

		{#if p.bioguide_id}
			<p class="text-sm text-muted-foreground">
				<a href="/backtests/new?strategy=congress_copy&members={p.bioguide_id}" class="underline">
					Backtest copying this member
				</a>: buying their purchases the day after each report was filed, next to buying them on the
				trade date.
			</p>
		{/if}

		<Disclaimer />
	</div>
{/if}

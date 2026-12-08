<script lang="ts">
	/** Returns after a member's purchases and sales: from the first open after the report was
	 * filed (what copying it could get), and from the trade date (not achievable: the gap is what
	 * the reporting delay cost). */
	import { api, unwrap } from '#lib/api/client.js';
	import type {
		EntryReturns,
		HorizonReturn,
		MemberReturnSummary,
		MemberReturns,
		MemberTradeReturns,
		ReturnStats
	} from '#lib/api/types.js';
	import DataTable from '#lib/components/DataTable.svelte';
	import type { Column } from '#lib/components/data-table.js';
	import { day, percent, price, range, rangeExact, signedPercent } from '#lib/format.js';

	let { member }: { member: string } = $props();

	let data = $state<MemberReturns | null>(null);
	let error = $state('');
	let benchmark = $state<string | null>(null);
	let measure = $state<'excess' | 'ret'>('excess');
	/** Which entry the table shows. */
	let entry = $state<'filed' | 'traded'>('filed');

	let request = 0;
	$effect(() => {
		const mine = ++request;
		error = '';
		api
			.GET('/api/members/{ref}/returns', {
				params: { path: { ref: member }, query: benchmark ? { benchmark } : {} }
			})
			.then(unwrap)
			.then((found) => {
				if (mine === request) data = found;
			})
			.catch((e: unknown) => {
				if (mine === request) error = e instanceof Error ? e.message : String(e);
			});
	});

	/** Those with prices first (latest reported first within each). */
	const events = $derived(
		[...(data?.events ?? [])].sort(
			(a, b) => Number(a.filed.status === 'no_prices') - Number(b.filed.status === 'no_prices')
		)
	);
	const bench = $derived(data?.benchmark ?? null);
	const shown = $derived(bench ? measure : 'ret');
	const measured = $derived(events.filter((e) => e.filed.status === 'ok').length);
	const sides = $derived(
		(['buy', 'sell'] as const).filter((side) =>
			(data?.summary ?? []).some((s) => s.side === side && s.filed.count > 0)
		)
	);

	function filedStats(s: MemberReturnSummary): ReturnStats {
		return shown === 'excess' ? s.filed_excess : s.filed;
	}
	function tradedStats(s: MemberReturnSummary): ReturnStats {
		return shown === 'excess' ? s.traded_excess : s.traded;
	}
	function gap(s: MemberReturnSummary): number | null {
		const f = filedStats(s).mean;
		const t = tradedStats(s).mean;
		return f === null || t === null ? null : f - t;
	}

	function value(h: HorizonReturn | undefined): number | null {
		if (!h) return null;
		return shown === 'excess' ? h.excess : h.ret;
	}

	const STATUS_TEXT: Record<string, string> = {
		pending: 'not yet',
		ended: 'prices end',
		no_prices: '—'
	};

	function title(e: MemberTradeReturns, r: EntryReturns, h: HorizonReturn): string {
		if (h.status === 'pending')
			return `Fewer than ${h.days} trading days since ${day(r.entry_date)}`;
		if (h.status === 'ended') return `${e.ticker}'s prices stop before ${h.days} trading days`;
		if (h.status === 'no_prices') return `No prices for ${e.ticker ?? 'this security'}`;
		const parts = [`${day(r.entry_date)} open to ${day(h.exit_date)} close`];
		parts.push(`return ${signedPercent(h.ret)}`);
		if (h.benchmark !== null) parts.push(`${bench} ${signedPercent(h.benchmark)}`);
		const other = entry === 'filed' ? e.traded : e.filed;
		const twin = other.returns.find((x) => x.days === h.days);
		if (twin?.status === 'ok')
			parts.push(
				`${entry === 'filed' ? 'from the trade date' : 'from the filing'} ${signedPercent(value(twin))}`
			);
		return parts.join(' · ');
	}

	const label = $derived(shown === 'excess' ? `vs ${bench}` : 'return');

	const columns: Column<MemberTradeReturns>[] = $derived([
		{
			id: 'filed_date',
			label: 'Reported',
			value: (e: MemberTradeReturns) => e.filed_date,
			cell: reportedCell
		},
		{
			id: 'security',
			label: 'Security',
			value: (e: MemberTradeReturns) => e.ticker ?? e.issuer?.name ?? '',
			cell: securityCell,
			csv: (e: MemberTradeReturns) => `${e.issuer?.name ?? ''} (${e.ticker ?? ''})`
		},
		{ id: 'side', label: 'Side', value: (e: MemberTradeReturns) => e.side, cell: sideCell },
		{
			id: 'amount',
			label: 'Amount',
			value: (e: MemberTradeReturns) => e.amount_high ?? e.amount_low,
			cell: amountCell,
			csv: (e: MemberTradeReturns) => rangeExact(e.amount_low, e.amount_high),
			align: 'right',
			class: 'hidden md:table-cell'
		},
		{
			id: 'entry',
			label: 'Entry',
			value: (e: MemberTradeReturns) => e[entry].entry_date,
			cell: entryCell,
			class: 'hidden md:table-cell'
		},
		...(data?.horizons ?? []).map((days, i): Column<MemberTradeReturns> => ({
			id: `h${days}`,
			label: `${days}d ${label}`,
			value: (e: MemberTradeReturns) => value(e[entry].returns[i]),
			cell: [h0, h1, h2, h3][i],
			align: 'right'
		}))
	]);

	const toggle =
		'px-2.5 py-1 text-xs hover:bg-muted aria-pressed:bg-foreground aria-pressed:text-background';
</script>

{#snippet reportedCell(e: MemberTradeReturns)}
	<a href="/congress/{e.source}/{e.doc_id}" class="tabular hover:underline">{day(e.filed_date)}</a>
	<span class="block text-xs text-muted-foreground">
		traded {day(e.first_txn_date)}{e.last_txn_date !== e.first_txn_date
			? `–${day(e.last_txn_date)}`
			: ''}
	</span>
{/snippet}

{#snippet securityCell(e: MemberTradeReturns)}
	{#if e.issuer}
		<a href="/company/{e.issuer.cik}" class="hover:underline">{e.ticker ?? e.issuer.name}</a>
		<span class="block max-w-48 truncate text-xs text-muted-foreground">{e.issuer.name}</span>
	{:else}
		{e.ticker ?? '—'}
	{/if}
{/snippet}

{#snippet sideCell(e: MemberTradeReturns)}
	<span
		class="rounded px-1.5 py-0.5 text-xs font-medium {e.side === 'buy'
			? 'bg-buy/15 text-buy'
			: 'bg-sell/15 text-sell'}"
	>
		{e.side === 'buy' ? 'Buy' : 'Sell'}
	</span>
	{#if e.rows > 1}<span class="ml-1 text-xs text-muted-foreground">{e.rows} rows</span>{/if}
{/snippet}

{#snippet amountCell(e: MemberTradeReturns)}
	<span class="text-estimate" title={rangeExact(e.amount_low, e.amount_high)}>
		{range(e.amount_low, e.amount_high)}
	</span>
{/snippet}

{#snippet entryCell(e: MemberTradeReturns)}
	{@const r = e[entry]}
	{#if r.entry_date}
		{day(r.entry_date)}
		<span class="block text-xs text-muted-foreground">open {price(r.entry_price)}</span>
	{:else if r.status === 'pending'}
		<span class="text-muted-foreground">next open</span>
	{:else}
		<span class="text-muted-foreground">—</span>
	{/if}
{/snippet}

{#snippet h0(e: MemberTradeReturns)}{@render returnCell(e, e[entry].returns[0])}{/snippet}
{#snippet h1(e: MemberTradeReturns)}{@render returnCell(e, e[entry].returns[1])}{/snippet}
{#snippet h2(e: MemberTradeReturns)}{@render returnCell(e, e[entry].returns[2])}{/snippet}
{#snippet h3(e: MemberTradeReturns)}{@render returnCell(e, e[entry].returns[3])}{/snippet}

{#snippet returnCell(e: MemberTradeReturns, h: HorizonReturn | undefined)}
	{#if !h}
		<span class="text-muted-foreground">—</span>
	{:else if h.status === 'ok'}
		<span title={title(e, e[entry], h)}>{signedPercent(value(h))}</span>
	{:else}
		<span class="text-xs text-muted-foreground" title={title(e, e[entry], h)}>
			{STATUS_TEXT[h.status] ?? '—'}
		</span>
	{/if}
{/snippet}

<section class="space-y-3" aria-labelledby="member-returns-heading">
	<div class="flex flex-wrap items-baseline gap-x-4 gap-y-2">
		<h2 id="member-returns-heading" class="text-lg font-semibold">Returns after trades</h2>
		{#if data && events.length}
			<div class="flex flex-wrap items-center gap-3 text-sm">
				{#if bench}
					<div class="flex overflow-hidden rounded-md border" role="group" aria-label="Show">
						<button
							type="button"
							class={toggle}
							aria-pressed={measure === 'excess'}
							onclick={() => (measure = 'excess')}
						>
							vs {bench}
						</button>
						<button
							type="button"
							class={toggle}
							aria-pressed={measure === 'ret'}
							onclick={() => (measure = 'ret')}
						>
							Return
						</button>
					</div>
				{/if}
				{#if data.benchmarks.length > 1}
					<label class="flex items-center gap-1.5">
						<span class="text-xs text-muted-foreground">Benchmark</span>
						<select
							class="h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
							value={benchmark ?? data.benchmarks[0]}
							onchange={(e) => (benchmark = e.currentTarget.value)}
						>
							{#each data.benchmarks as b (b)}
								<option value={b}>{b}</option>
							{/each}
						</select>
					</label>
				{/if}
			</div>
		{/if}
	</div>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load returns: {error}</p>
	{:else if !data}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else if events.length === 0}
		<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
			No purchases or sales of securities carney can price.
		</p>
	{:else}
		<p class="max-w-3xl text-xs text-muted-foreground">
			Each report's purchases (or sales) of one security count once. Returns run from the first
			opening price after the report was filed to the close 5, 20, 60 and 120 trading days later,
			with dividends. “From the trade date” starts at the first open on or after the trade instead:
			nobody copying the report could have had it, so the difference (“filing less trade date”) is
			what the reporting delay cost a copier.
			{#if bench}“vs {bench}” is the difference from {bench} over the same days.{/if}
			{measured} of {events.length} have prices.
		</p>

		{#if sides.length}
			<div class="grid gap-4 md:grid-cols-2">
				{#each sides as side (side)}
					{@const rows = (data.summary ?? []).filter((s) => s.side === side)}
					<div class="overflow-x-auto rounded-lg border">
						<table class="w-full text-sm">
							<caption class="px-3 pt-2 text-left text-sm font-medium">
								After {side === 'buy' ? 'purchases' : 'sales'}
								<span class="font-normal text-muted-foreground">
									· average {shown === 'excess' ? `against ${bench}` : 'return'}
								</span>
							</caption>
							<thead>
								<tr class="text-xs text-muted-foreground">
									<th class="px-3 py-1.5 text-left font-normal"></th>
									{#each rows as s (s.days)}
										<th class="px-3 py-1.5 text-right font-normal">{s.days} days</th>
									{/each}
								</tr>
							</thead>
							<tbody class="tabular">
								<tr>
									<th class="px-3 py-1 text-left font-normal text-muted-foreground">
										From the filing
									</th>
									{#each rows as s (s.days)}
										<td
											class="px-3 py-1 text-right font-medium"
											title={filedStats(s).stderr === null
												? ''
												: `±${percent(filedStats(s).stderr)} standard error`}
										>
											{signedPercent(filedStats(s).mean)}
										</td>
									{/each}
								</tr>
								<tr>
									<th class="px-3 py-1 text-left font-normal text-muted-foreground">
										From the trade date
										<span class="block text-xs">not achievable</span>
									</th>
									{#each rows as s (s.days)}
										<td class="px-3 py-1 text-right text-muted-foreground">
											{signedPercent(tradedStats(s).mean)}
										</td>
									{/each}
								</tr>
								<tr>
									<th class="px-3 py-1 text-left font-normal text-muted-foreground">
										Filing less trade date
									</th>
									{#each rows as s (s.days)}
										<td class="px-3 py-1 text-right">{signedPercent(gap(s))}</td>
									{/each}
								</tr>
								<tr>
									<th class="px-3 py-1 pb-2 text-left font-normal text-muted-foreground">
										Counted
									</th>
									{#each rows as s (s.days)}
										<td class="px-3 py-1 pb-2 text-right text-muted-foreground">
											{filedStats(s).count}
										</td>
									{/each}
								</tr>
							</tbody>
						</table>
					</div>
				{/each}
			</div>
			<p class="text-xs text-muted-foreground">
				Averages count only trades with a return from both dates at that horizon. Amounts are
				ranges, so these are not weighted by size. A handful of trades says little about the next
				one.
			</p>
		{/if}

		<div
			class="flex w-fit overflow-hidden rounded-md border text-sm"
			role="group"
			aria-label="Table shows"
		>
			<button
				type="button"
				class={toggle}
				aria-pressed={entry === 'filed'}
				onclick={() => (entry = 'filed')}
			>
				From the filing
			</button>
			<button
				type="button"
				class={toggle}
				aria-pressed={entry === 'traded'}
				onclick={() => (entry = 'traded')}
			>
				From the trade date (not achievable)
			</button>
		</div>

		<DataTable
			rows={events}
			{columns}
			filename="carney-member-{member}-returns-{entry}.csv"
			limit={25}
			empty="No trades."
		/>
	{/if}
</section>

<script lang="ts">
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type {
		FundFiling,
		FundQuarter,
		HoldingsPage,
		ManagerDetail,
		SectorWeight
	} from '#lib/api/types.js';
	import BarList from '#lib/components/BarList.svelte';
	import ColumnChart from '#lib/components/ColumnChart.svelte';
	import DataTable from '#lib/components/DataTable.svelte';
	import type { Column } from '#lib/components/data-table.js';
	import Freshness from '#lib/components/Freshness.svelte';
	import HoldingsTable from '#lib/components/HoldingsTable.svelte';
	import {
		FORM13F_FLAG_LABELS,
		day,
		integer,
		money,
		moneyExact,
		percent,
		quarterLabel,
		share,
		signedPercent
	} from '#lib/format.js';

	let detail = $state<ManagerDetail | null>(null);
	let error = $state('');
	let quarter = $state('');
	let sectors = $state<SectorWeight[] | null>(null);
	let filings = $state<FundFiling[]>([]);

	$effect(() => {
		const cik = page.params.cik ?? '';
		detail = null;
		error = '';
		quarter = '';
		api
			.GET('/api/managers/{cik}', { params: { path: { cik } } })
			.then(unwrap)
			.then((found) => {
				detail = found;
				quarter = found.quarters[0]?.quarter ?? '';
			})
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)));
	});

	$effect(() => {
		const cik = page.params.cik ?? '';
		if (!quarter) return;
		sectors = null;
		api
			.GET('/api/managers/{cik}/sectors', { params: { path: { cik }, query: { quarter } } })
			.then(unwrap)
			.then((found) => (sectors = found))
			.catch(() => (sectors = []));
	});

	const current = $derived<FundQuarter | null>(
		detail?.quarters.find((q) => q.quarter === quarter) ?? null
	);
	const history = $derived(detail ? [...detail.quarters].reverse() : []);
	const valueChange = $derived(
		current?.has_previous && current.prev_long_value
			? current.long_value / current.prev_long_value - 1
			: null
	);

	const quarterColumns: Column<FundQuarter>[] = [
		{ id: 'quarter', label: 'Quarter', value: (q) => q.quarter, cell: quarterCell },
		{
			id: 'long_value',
			label: 'Long value',
			value: (q) => q.long_value,
			cell: valueCell,
			align: 'right'
		},
		{ id: 'positions', label: 'Positions', value: (q) => q.positions, align: 'right' },
		{ id: 'top10', label: 'Top 10', value: (q) => q.top10_weight, cell: topCell, align: 'right' },
		{
			id: 'turnover',
			label: 'Turnover',
			value: (q) => q.turnover,
			cell: turnoverCell,
			align: 'right'
		},
		{
			id: 'new',
			label: 'New',
			value: (q) => (q.has_previous ? q.new_positions : null),
			align: 'right'
		},
		{
			id: 'sold_out',
			label: 'Sold out',
			value: (q) => (q.has_previous ? q.sold_out : null),
			align: 'right'
		},
		{ id: 'filed', label: 'Filed', value: (q) => q.last_public, cell: filedCell }
	];
</script>

<svelte:head><title>{detail ? `${detail.name} · ` : ''}carney</title></svelte:head>

{#snippet quarterCell(q: FundQuarter)}
	<button type="button" class="underline" onclick={() => (quarter = q.quarter)}>
		{quarterLabel(q.quarter)}
	</button>
{/snippet}
{#snippet valueCell(q: FundQuarter)}<span title={moneyExact(q.long_value)}>
		{money(q.long_value)}
	</span>{/snippet}
{#snippet topCell(q: FundQuarter)}{share(q.top10_weight)}{/snippet}
{#snippet turnoverCell(q: FundQuarter)}{percent(q.turnover)}{/snippet}
{#snippet filedCell(q: FundQuarter)}
	{day(q.first_public)}{q.last_public !== q.first_public ? ` – ${day(q.last_public)}` : ''}
{/snippet}

{#snippet tile(label: string, value: string, note: string, title = '')}
	<div class="rounded-lg border p-3" {title}>
		<div class="text-xs text-muted-foreground">{label}</div>
		<div class="tabular text-lg font-semibold">{value}</div>
		<div class="text-xs text-muted-foreground">{note}</div>
	</div>
{/snippet}

{#if error}
	<p class="text-sm text-destructive" role="alert">
		{error.startsWith('404') ? `No 13F filer with CIK ${page.params.cik} is loaded.` : error}
	</p>
{:else if !detail}
	<p class="text-sm text-muted-foreground">Loading…</p>
{:else}
	<div class="space-y-8">
		<header class="space-y-1">
			<h1 class="text-2xl font-semibold tracking-tight">{detail.name}</h1>
			<p class="text-sm text-muted-foreground">
				Institutional investment manager · CIK {detail.cik}
				{#if detail.file_number}· file {detail.file_number}{/if}
				·
				<a href={detail.sec_url} target="_blank" rel="noopener noreferrer" class="underline">
					13F filings on EDGAR ↗
				</a>
				{#if detail.has_insider_filings}
					· <a href="/insider/{detail.cik}" class="underline">insider filings</a>
				{/if}
			</p>
			{#if detail.included_managers.length}
				<p class="text-xs text-muted-foreground">
					Its reports include {detail.included_managers.length} other manager{detail
						.included_managers.length === 1
						? ''
						: 's'}: {detail.included_managers
						.map((m) => m.name ?? m.file_number ?? m.cik)
						.slice(0, 5)
						.join('; ')}{detail.included_managers.length > 5 ? '; …' : ''}
				</p>
			{/if}
			{#if detail.notice}
				<p class="text-xs text-muted-foreground">
					For {quarterLabel(detail.notice.quarter)} it filed a notice (13F-NT, {day(
						detail.notice.public_date
					)}): its holdings are reported by {detail.notice.reported_by
						.map((m) => m.name ?? m.file_number ?? m.cik)
						.join('; ') || 'other managers'}.
				</p>
			{/if}
			<Freshness source="sec-13f" noun="13F filings" />
		</header>

		{#if !detail.quarters.length}
			<p class="text-sm text-muted-foreground">
				No holdings reports summarized yet{detail.rebuild_pending
					? ': the quarters are waiting to be rebuilt'
					: ''}.
			</p>
		{:else}
			{#if detail.rebuild_pending}
				<p class="text-sm text-estimate" role="status">
					New filings for this quarter are waiting to be processed: the summaries and changes below
					may be out of date.
				</p>
			{/if}

			<section class="space-y-3">
				<div class="flex flex-wrap items-center gap-3">
					<h2 class="text-lg font-semibold">Holdings</h2>
					<label class="flex items-center gap-1 text-sm">
						<span class="text-muted-foreground">Quarter (period of report)</span>
						<select class="h-8 rounded-md border bg-background px-2 text-sm" bind:value={quarter}>
							{#each detail.quarters as q (q.quarter)}
								<option value={q.quarter}>{quarterLabel(q.quarter)}</option>
							{/each}
						</select>
					</label>
				</div>

				{#if current}
					<div class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
						{@render tile(
							'Long value',
							money(current.long_value),
							valueChange === null
								? 'no report the quarter before'
								: `${signedPercent(valueChange)} vs the quarter before`,
							'Shares and principal amounts at quarter-end prices, as reported (options excluded)'
						)}
						{@render tile(
							'Positions',
							integer(current.positions),
							current.options ? `and ${integer(current.options)} options` : 'no options'
						)}
						{@render tile(
							'Top 10 weight',
							share(current.top10_weight),
							'of the long value',
							'Share of the long value in the 10 largest positions'
						)}
						{@render tile(
							'Turnover',
							percent(current.turnover),
							current.has_previous ? 'quarter over quarter' : 'no report the quarter before',
							'The smaller of bought and sold, over the average long value of the two quarters, at the manager’s own implied prices'
						)}
						{@render tile(
							'New · sold out',
							current.has_previous
								? `${integer(current.new_positions)} · ${integer(current.sold_out)}`
								: '—',
							current.has_previous
								? `${integer(current.added)} added, ${integer(current.reduced)} reduced`
								: 'first report'
						)}
						{@render tile(
							'Filed',
							day(current.last_public),
							current.first_public !== current.last_public
								? `first filed ${day(current.first_public)}`
								: 'public date'
						)}
					</div>
					{#if current.flags.length}
						<ul class="space-y-0.5 text-xs text-estimate">
							{#each current.flags as flag (flag)}
								<li>{FORM13F_FLAG_LABELS[flag] ?? flag}</li>
							{/each}
						</ul>
					{/if}
				{/if}

				{#key quarter}
					<HoldingsTable
						cik={detail.cik}
						{quarter}
						onPage={(found: HoldingsPage) => (filings = found.filings)}
					/>
				{/key}

				{#if filings.length}
					<div class="space-y-1 text-xs text-muted-foreground">
						<p>Filings for {quarterLabel(quarter)}:</p>
						<ul class="space-y-0.5">
							{#each filings as f (f.accession)}
								<li>
									{#if f.url}
										<a href={f.url} target="_blank" rel="noopener noreferrer" class="underline">
											{f.form_type}
											{f.accession} ↗
										</a>
									{:else}
										{f.form_type} {f.accession}
									{/if}
									· filed {day(f.filed_date)}
									{#if f.effective_type && f.effective_type !== 'original'}
										· {f.effective_type.replace('_', ' ')}
									{/if}
									{#if !f.current}· replaced by a later filing{/if}
									{#if f.unit_fix !== 1}· values corrected ×{f.unit_fix}{/if}
									{#if f.confidential_omitted}· some holdings omitted (confidential treatment){/if}
								</li>
							{/each}
						</ul>
					</div>
				{/if}
			</section>

			<section class="grid gap-8 lg:grid-cols-2">
				<div class="space-y-3">
					<h2 class="text-lg font-semibold">Long value by quarter</h2>
					<ColumnChart
						label="Long value by quarter"
						points={history.map((q) => ({
							label: quarterLabel(q.quarter),
							value: q.long_value,
							detail: `${integer(q.positions)} positions`
						}))}
						format={money}
					/>
				</div>
				<div class="space-y-3">
					<h2 class="text-lg font-semibold">Sectors, {quarterLabel(quarter)}</h2>
					{#if sectors === null}
						<p class="text-sm text-muted-foreground">Loading…</p>
					{:else if sectors.length}
						<BarList
							label="Long value by sector"
							rows={sectors.slice(0, 12).map((s) => ({
								name: s.name,
								value: s.value,
								figure: share(s.weight),
								detail: `${money(s.value)}, ${integer(s.positions)} positions`
							}))}
						/>
						<p class="text-xs text-muted-foreground">
							By the companies’ SIC major group; funds and companies without a code are
							unclassified.
						</p>
					{:else}
						<p class="text-sm text-muted-foreground">No positions.</p>
					{/if}
				</div>
			</section>

			<section class="space-y-3">
				<h2 class="text-lg font-semibold">Quarters</h2>
				<DataTable
					rows={detail.quarters}
					columns={quarterColumns}
					filename="carney-fund-{detail.cik}-quarters.csv"
					sort={{ id: 'quarter', descending: true }}
				/>
				<p class="text-xs text-muted-foreground">
					Values are as reported at each quarter’s end (corrected when a filing’s units were off).
					<a href="/backtests/new?strategy=fund_copy&manager={detail.cik}" class="underline">
						Backtest copying this fund
					</a>: buying its holdings the day after each report was filed, next to holding them from
					the quarter’s end.
				</p>
			</section>
		{/if}
	</div>
{/if}

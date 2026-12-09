<script lang="ts">
	/** One backtest (BT-5 to BT-9, BT-13): progress while it runs, then its report. */
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type { EquityCurves, PeriodReport, RunDetail } from '#lib/api/types.js';
	import {
		ACTIVE,
		CURVE_METRICS,
		METRICS,
		OUTCOME_LABELS,
		EXIT_LABELS,
		STATUS_LABELS,
		curveValue
	} from '#lib/backtests.js';
	import Disclaimer from '#lib/components/Disclaimer.svelte';
	import EquityChart, { type Curve } from '#lib/components/EquityChart.svelte';
	import RunTrades from '#lib/components/RunTrades.svelte';
	import { dateTime, day, duration, integer, money, share, signedPercent } from '#lib/format.js';

	const id = $derived(Number(page.params.id));

	let run = $state<RunDetail | null>(null);
	let equity = $state<EquityCurves | null>(null);
	let error = $state('');
	let cancelling = $state(false);

	async function load(runId: number) {
		try {
			const found = unwrap(
				await api.GET('/api/backtests/{run_id}', { params: { path: { run_id: runId } } })
			);
			if (runId !== id) return;
			run = found;
			error = '';
			if (found.status === 'succeeded' && !equity) {
				equity = unwrap(
					await api.GET('/api/backtests/{run_id}/equity', { params: { path: { run_id: runId } } })
				);
			}
		} catch (e) {
			error = e instanceof Error ? e.message : String(e);
		}
	}

	$effect(() => {
		const runId = id;
		run = null;
		equity = null;
		void load(runId);
		const timer = setInterval(() => {
			if (run && ACTIVE.has(run.status)) void load(runId);
		}, 2000);
		return () => clearInterval(timer);
	});

	async function cancel() {
		cancelling = true;
		await api.POST('/api/backtests/{run_id}/cancel', { params: { path: { run_id: id } } });
		cancelling = false;
		void load(id);
	}

	const report = $derived(run?.metrics ?? null);
	const periods = $derived.by(() => {
		if (!report) return [];
		const out: { key: string; label: string; help: string; p: PeriodReport }[] = [];
		const p = report.periods;
		if (p.train)
			out.push({
				key: 'train',
				label: 'Training',
				help: `From the start to the day before ${day(report.holdout_from)}: tune on this.`,
				p: p.train
			});
		if (p.holdout)
			out.push({
				key: 'holdout',
				label: 'Holdout',
				help: `From ${day(report.holdout_from)}: the only out-of-sample evidence. Look once.`,
				p: p.holdout
			});
		out.push({ key: 'full', label: 'Whole period', help: 'Start to end.', p: p.full });
		return out;
	});

	const curves = $derived.by((): Curve[] => {
		if (!equity) return [];
		return equity.series.map((s) => ({
			name: seriesLabel(s.name),
			muted: s.name !== 'strategy',
			points: equity!.dates.map((d, i): [string, number | null] => [d, s.values[i] ?? null])
		}));
	});

	const yearColumns = $derived.by(() => {
		const keys: string[] = [];
		for (const row of run?.yearly ?? [])
			for (const k of Object.keys(row)) if (k !== 'year' && !keys.includes(k)) keys.push(k);
		const order = ['strategy', 'as_held'];
		return [...order.filter((k) => keys.includes(k)), ...keys.filter((k) => !order.includes(k))];
	});

	function seriesLabel(key: string): string {
		return key === 'strategy'
			? 'Strategy'
			: key === 'as_held'
				? (run?.as_held_label ?? 'As held')
				: key;
	}

	const bias = $derived(run?.bias ?? null);
	const UNPARSED_SOURCES: Record<string, string> = {
		'sec-insider': 'insider filings',
		'sec-13f': '13F filings',
		'congress-house': 'House reports',
		'congress-senate': 'Senate reports'
	};
	const paramEntries = $derived(Object.entries(run?.params ?? {}));
	const snapshot = $derived(run?.snapshot ?? {});
	const attemptsWarn = $derived((run?.attempts.variants ?? 0) > 1);

	function paramText(value: unknown): string {
		if (value === null || value === undefined) return '—';
		if (Array.isArray(value)) return value.length ? value.map(paramText).join(', ') : '—';
		if (typeof value === 'string') return value;
		return JSON.stringify(value);
	}

	const th = 'px-3 py-1.5 text-left font-normal text-muted-foreground';
	const td = 'px-3 py-1 text-right tabular';
</script>

<svelte:head><title>Backtest {page.params.id} · carney</title></svelte:head>

<div class="space-y-6">
	<header class="space-y-2">
		<a href="/backtests" class="text-sm text-muted-foreground hover:underline">← Backtests</a>
		{#if run}
			<div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
				<h1 class="text-2xl font-semibold tracking-tight">{run.title}</h1>
				<span class="text-sm text-muted-foreground">
					#{run.id} · {day(run.start)} to {run.end ? day(run.end) : 'latest prices'}
					{#if run.holdout_from}· holdout from {day(run.holdout_from)}{/if}
				</span>
			</div>
		{:else}
			<h1 class="text-2xl font-semibold tracking-tight">Backtest {page.params.id}</h1>
		{/if}
		<Disclaimer />
	</header>

	{#if error && !run}
		<p class="text-sm text-destructive" role="alert">
			{error.startsWith('404') ? 'No such backtest.' : `Could not load: ${error}`}
		</p>
	{:else if !run}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else}
		{#if attemptsWarn}
			<p class="rounded-md border border-estimate/50 bg-estimate/10 px-3 py-2 text-sm" role="note">
				<span class="font-medium">{run.attempts.variants} variants</span> of this strategy have been
				tried on overlapping periods ({run.attempts.runs} runs). The best of many tries is likely luck:
				trust the holdout, and only if you looked at it once.
			</p>
		{/if}

		{#if ACTIVE.has(run.status)}
			<section class="space-y-3 rounded-lg border p-4" aria-live="polite">
				<div class="flex flex-wrap items-center gap-3 text-sm">
					<span class="font-medium">{STATUS_LABELS[run.status]}</span>
					<span class="text-muted-foreground">{run.stage ?? ''}</span>
					<button
						type="button"
						class="ml-auto rounded-md border px-3 py-1 text-sm hover:bg-muted disabled:opacity-50"
						disabled={cancelling || run.status === 'cancelling'}
						onclick={cancel}
					>
						Cancel
					</button>
				</div>
				<div
					class="h-2 overflow-hidden rounded-full bg-muted"
					role="progressbar"
					aria-valuemin={0}
					aria-valuemax={100}
					aria-valuenow={Math.round(run.progress * 100)}
				>
					<div
						class="h-full bg-foreground transition-all"
						style="width: {run.progress * 100}%"
					></div>
				</div>
				{#if run.status === 'queued'}
					<p class="text-xs text-muted-foreground">
						Waiting for a worker (<code>make worker</code>). Queued {dateTime(run.created_at)}.
					</p>
				{/if}
			</section>
		{:else if run.status === 'failed'}
			<p
				class="rounded-md border border-destructive/50 px-3 py-2 text-sm text-destructive"
				role="alert"
			>
				Failed: {run.error}
			</p>
		{:else if run.status === 'cancelled'}
			<p class="text-sm text-muted-foreground">Cancelled.</p>
		{/if}

		{#if report}
			<section class="space-y-2" aria-labelledby="equity-heading">
				<h2 id="equity-heading" class="text-lg font-semibold">Equity</h2>
				{#if equity}
					<EquityChart {curves} holdoutFrom={report.holdout_from} />
				{/if}
				<p class="text-xs text-muted-foreground">
					Each day’s close, from {money(run.params.capital as number)}, costs and dividends in.
					Benchmarks are bought at the first price and held.
					{#if report.as_held}{run.as_held_note}{/if}
				</p>
			</section>

			<section class="space-y-2" aria-labelledby="metrics-heading">
				<h2 id="metrics-heading" class="text-lg font-semibold">Results</h2>
				<div class="overflow-x-auto rounded-lg border">
					<table class="w-full text-sm">
						<thead>
							<tr class="text-xs">
								<th class={th}></th>
								{#each periods as period (period.key)}
									<th class="px-3 py-1.5 text-right font-medium" title={period.help}>
										{period.label}
										<div class="font-normal text-muted-foreground">
											{day(period.p.start)} – {day(period.p.end)}
										</div>
									</th>
								{/each}
							</tr>
						</thead>
						<tbody>
							{#each METRICS as m (m.id)}
								<tr class="border-t">
									<th class={th} title={m.help}>
										<span class="underline decoration-dotted underline-offset-2">{m.label}</span>
									</th>
									{#each periods as period (period.key)}
										<td
											class="{td} {period.key === 'holdout' ? 'font-medium' : ''}"
											title={m.id === 'max_drawdown' && period.p.drawdown_peak
												? `Peak ${day(period.p.drawdown_peak)}, trough ${day(period.p.drawdown_trough)}`
												: undefined}
										>
											{m.format(m.value(period.p))}
										</td>
									{/each}
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
				<p class="text-xs text-muted-foreground">
					Beta, alpha and “vs benchmark” use {report.benchmark ?? 'no benchmark'}. Costs paid
					{money(report.costs)}; bought {money(report.bought)}, sold {money(report.sold)}; final
					equity {money(report.final_equity)}.
				</p>

				{#if periods.length}
					{@const full = report.periods.full}
					<div class="overflow-x-auto rounded-lg border">
						<table class="w-full text-sm">
							<caption class="px-3 pt-2 text-left text-sm font-medium">
								Against the benchmarks{report.as_held
									? ` and ${run.as_held_label.toLowerCase()}`
									: ''} · whole period
							</caption>
							<thead>
								<tr class="text-xs text-muted-foreground">
									<th class={th}></th>
									{#each CURVE_METRICS as m (m.id)}
										<th class="px-3 py-1.5 text-right font-normal" title={m.help}>{m.label}</th>
									{/each}
								</tr>
							</thead>
							<tbody>
								<tr class="border-t">
									<th class="{th} text-foreground">Strategy</th>
									{#each CURVE_METRICS as m (m.id)}
										<td class={td}>{m.format(curveValue(m.id, full))}</td>
									{/each}
								</tr>
								{#if report.as_held}
									<tr class="border-t">
										<th class={th} title="Not achievable by a copier">{run.as_held_label}</th>
										{#each CURVE_METRICS as m (m.id)}
											<td class={td}>{m.format(curveValue(m.id, report.as_held.full))}</td>
										{/each}
									</tr>
								{/if}
								{#each Object.entries(full.benchmarks) as [ticker, b] (ticker)}
									<tr class="border-t">
										<th class={th}>{ticker}</th>
										{#each CURVE_METRICS as m (m.id)}
											<td class={td}>{m.format(curveValue(m.id, b as never))}</td>
										{/each}
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				{/if}
			</section>

			{#if run.yearly.length}
				<section class="space-y-2" aria-labelledby="years-heading">
					<h2 id="years-heading" class="text-lg font-semibold">Year by year</h2>
					<div class="overflow-x-auto rounded-lg border">
						<table class="w-full text-sm">
							<thead>
								<tr class="text-xs text-muted-foreground">
									<th class={th} title="Calendar year (the first and last may be partial)">Year</th>
									{#each yearColumns as key (key)}
										<th class="px-3 py-1.5 text-right font-normal">{seriesLabel(key)}</th>
									{/each}
								</tr>
							</thead>
							<tbody>
								{#each run.yearly as row (row.year)}
									<tr class="border-t">
										<th class="{th} tabular text-foreground">{row.year}</th>
										{#each yearColumns as key (key)}
											<td class={td}>{signedPercent(row[key])}</td>
										{/each}
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
				</section>
			{/if}

			<RunTrades runId={run.id} />
		{/if}

		{#if bias}
			<section class="space-y-2" aria-labelledby="bias-heading">
				<h2 id="bias-heading" class="text-lg font-semibold">What the run couldn’t trade</h2>
				<p class="text-sm">
					{integer(bias.signals.count)} signals ({money(bias.signals.value)} disclosed).
					<span class={(bias.data_skipped.share ?? 0) > 0.2 ? 'font-medium text-estimate' : ''}>
						{share(bias.data_skipped.share)} of them ({share(bias.data_skipped.value_share)} by value)
						were skipped for missing data
					</span>: the results describe the rest.
				</p>
				<div class="grid grid-cols-1 gap-4 md:grid-cols-2">
					<div class="overflow-x-auto rounded-lg border">
						<table class="w-full text-sm">
							<thead>
								<tr class="text-xs text-muted-foreground">
									<th class={th}>Signal</th>
									<th class="px-3 py-1.5 text-right font-normal">Count</th>
									<th class="px-3 py-1.5 text-right font-normal">Value</th>
								</tr>
							</thead>
							<tbody>
								{#each Object.entries(bias.outcomes) as [key, t] (key)}
									<tr class="border-t">
										<th class={th} title={OUTCOME_LABELS[key]?.help}>
											{OUTCOME_LABELS[key]?.label ?? key}
										</th>
										<td class={td}>{integer(t.count)}</td>
										<td class={td}>{money(t.value)}</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
					<div class="overflow-x-auto rounded-lg border">
						<table class="w-full text-sm">
							<thead>
								<tr class="text-xs text-muted-foreground">
									<th class={th}>Positions closed by</th>
									<th class="px-3 py-1.5 text-right font-normal">Count</th>
								</tr>
							</thead>
							<tbody>
								{#each Object.entries(bias.exits) as [key, n] (key)}
									<tr class="border-t">
										<th class={th}>{EXIT_LABELS[key] ?? key}</th>
										<td class={td}>{integer(n)}</td>
									</tr>
								{:else}
									<tr><td class="px-3 py-2 text-muted-foreground" colspan="2">None.</td></tr>
								{/each}
							</tbody>
						</table>
					</div>
				</div>
				{#if Object.values(bias.unparsed).some((n) => n > 0)}
					<p class="text-sm">
						Documents carney couldn’t read in the run’s period (failed to fetch or parse; for
						Congress, scans nobody has entered rows for), so their disclosures are missing:
						{Object.entries(bias.unparsed)
							.filter(([, n]) => n > 0)
							.map(([source, n]) => `${UNPARSED_SOURCES[source] ?? source} ${integer(n)}`)
							.join(', ')}.
					</p>
				{/if}
				<ul class="list-disc space-y-1 pl-5 text-xs text-muted-foreground">
					{#each bias.notes as note (note)}
						<li>{note}</li>
					{/each}
				</ul>
			</section>
		{/if}

		<section class="grid grid-cols-1 gap-4 md:grid-cols-2" aria-label="Parameters and data">
			<div class="space-y-2">
				<h2 class="text-lg font-semibold">Parameters</h2>
				<dl class="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
					{#each paramEntries as [key, value] (key)}
						<dt class="text-muted-foreground">{key}</dt>
						<dd class="break-all">{paramText(value)}</dd>
					{/each}
				</dl>
				<p class="text-xs text-muted-foreground">
					Variant {run.variant.slice(0, 10)}: runs differing only in period, capital or benchmarks
					share it.
				</p>
			</div>
			<div class="space-y-2">
				<h2 class="text-lg font-semibold">Data it saw</h2>
				<dl class="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
					<dt class="text-muted-foreground">Latest insider filing</dt>
					<dd>{day(snapshot.insider as string | null)}</dd>
					<dt class="text-muted-foreground">Latest 13F filing</dt>
					<dd>{day(snapshot['13f'] as string | null)}</dd>
					<dt class="text-muted-foreground">Latest price</dt>
					<dd>{day(snapshot.prices as string | null)}</dd>
					<dt class="text-muted-foreground">Ran</dt>
					<dd>
						{dateTime(run.started_at)}{#if run.finished_at}, took {duration(
								run.started_at,
								run.finished_at
							)}{/if}
					</dd>
				</dl>
			</div>
		</section>
	{/if}
</div>

<script lang="ts">
	/** Up to five runs side by side (BT-12): their equity curves rebased to 1, and their metrics. */
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type { EquityCurves, PeriodReport, RunDetail } from '#lib/api/types.js';
	import { METRICS } from '#lib/backtests.js';
	import Disclaimer from '#lib/components/Disclaimer.svelte';
	import EquityChart, { type Curve } from '#lib/components/EquityChart.svelte';
	import { day } from '#lib/format.js';

	const ids = $derived(
		[
			...new Set(
				(page.url.searchParams.get('ids') ?? '')
					.split(',')
					.map(Number)
					.filter((n) => Number.isInteger(n) && n > 0)
			)
		].slice(0, 5)
	);

	let runs = $state<{ run: RunDetail; equity: EquityCurves | null }[]>([]);
	let error = $state('');
	let loading = $state(true);

	$effect(() => {
		const wanted = ids;
		loading = true;
		Promise.all(
			wanted.map(async (id) => {
				const path = { params: { path: { run_id: id } } };
				const run = unwrap(await api.GET('/api/backtests/{run_id}', path));
				const equity =
					run.status === 'succeeded'
						? unwrap(await api.GET('/api/backtests/{run_id}/equity', path))
						: null;
				return { run, equity };
			})
		)
			.then((found) => {
				runs = found;
				error = '';
			})
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)))
			.finally(() => (loading = false));
	});

	function name(run: RunDetail): string {
		return `#${run.id} ${run.title}`;
	}

	/** Each run's strategy curve, divided by its first value. */
	const curves = $derived(
		runs
			.filter((r) => r.equity)
			.map(({ run, equity }): Curve => {
				const values = equity!.series.find((s) => s.name === 'strategy')?.values ?? [];
				const first = values.find((v) => v !== null && v !== undefined) ?? 1;
				return {
					name: name(run),
					points: equity!.dates.map((d, i): [string, number | null] => [
						d,
						values[i] === null || values[i] === undefined ? null : values[i] / first
					])
				};
			})
	);

	type PeriodKey = 'full' | 'holdout';
	let period = $state<PeriodKey>('full');

	function report(run: RunDetail): PeriodReport | null {
		const p = run.metrics?.periods;
		if (!p) return null;
		return period === 'holdout' ? (p.holdout ?? null) : p.full;
	}

	const th = 'px-3 py-1.5 text-left font-normal text-muted-foreground';
</script>

<svelte:head><title>Compare backtests · carney</title></svelte:head>

<div class="space-y-6">
	<header class="space-y-2">
		<a href="/backtests" class="text-sm text-muted-foreground hover:underline">← Backtests</a>
		<h1 class="text-2xl font-semibold tracking-tight">Compare backtests</h1>
		<Disclaimer />
	</header>

	{#if ids.length === 0}
		<p class="text-sm text-muted-foreground">
			Pick runs to compare on the <a href="/backtests" class="underline">backtests page</a>.
		</p>
	{:else if error}
		<p class="text-sm text-destructive" role="alert">Could not load: {error}</p>
	{:else if loading && !runs.length}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else}
		<section class="space-y-2" aria-labelledby="curves-heading">
			<h2 id="curves-heading" class="text-lg font-semibold">Equity, rebased to 1</h2>
			<EquityChart {curves} rebased label="Equity curves of the compared runs, rebased to 1" />
			<p class="text-xs text-muted-foreground">
				Each run’s equity divided by its first day’s, so runs with different capital or periods can
				be read together.
			</p>
		</section>

		<section class="space-y-2" aria-labelledby="metrics-heading">
			<div class="flex flex-wrap items-center gap-3">
				<h2 id="metrics-heading" class="text-lg font-semibold">Results</h2>
				<div class="flex overflow-hidden rounded-md border" role="group" aria-label="Period">
					{#each [['full', 'Whole period'], ['holdout', 'Holdout']] as [key, label] (key)}
						<button
							type="button"
							class="px-2.5 py-1 text-xs hover:bg-muted aria-pressed:bg-foreground aria-pressed:text-background"
							aria-pressed={period === key}
							onclick={() => (period = key as PeriodKey)}
						>
							{label}
						</button>
					{/each}
				</div>
			</div>
			<div class="overflow-x-auto rounded-lg border">
				<table class="w-full text-sm">
					<thead>
						<tr class="text-xs">
							<th class={th}></th>
							{#each runs as { run } (run.id)}
								<th class="px-3 py-1.5 text-right font-medium">
									<a href="/backtests/{run.id}" class="hover:underline">{name(run)}</a>
									<div class="font-normal text-muted-foreground">
										{#if report(run)}
											{day(report(run)?.start)} – {day(report(run)?.end)}
										{:else}
											{period === 'holdout' ? 'no holdout' : run.status}
										{/if}
									</div>
								</th>
							{/each}
						</tr>
					</thead>
					<tbody>
						<tr class="border-t">
							<th class={th} title="Parameter sets of the strategy tried on overlapping periods">
								Variants tried
							</th>
							{#each runs as { run } (run.id)}
								<td
									class="tabular px-3 py-1 text-right {run.attempts.variants > 1
										? 'font-medium text-estimate'
										: ''}"
								>
									{run.attempts.variants}
								</td>
							{/each}
						</tr>
						{#each METRICS as m (m.id)}
							<tr class="border-t">
								<th class={th} title={m.help}>
									<span class="underline decoration-dotted underline-offset-2">{m.label}</span>
								</th>
								{#each runs as { run } (run.id)}
									{@const p = report(run)}
									<td class="tabular px-3 py-1 text-right">{p ? m.format(m.value(p)) : '—'}</td>
								{/each}
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		</section>
	{/if}
</div>

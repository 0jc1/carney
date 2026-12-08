<script lang="ts">
	/** A new backtest (BT-3, BT-11): pick a strategy, fill in the form its parameter schema makes.
	 * Links elsewhere (a cluster rule, a fund, the feed's filters) prefill it through the address. */
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type { StrategyInfo } from '#lib/api/types.js';
	import { fieldsOf, initial, paramsOf, type Field, type FormValue } from '#lib/backtests.js';
	import Disclaimer from '#lib/components/Disclaimer.svelte';

	let strategies = $state<StrategyInfo[]>([]);
	let error = $state('');
	let name = $state(page.url.searchParams.get('strategy') ?? '');
	let values = $state<Record<string, FormValue>>({});
	let problems = $state<Record<string, string>>({});
	let submitting = $state(false);
	let submitError = $state('');

	$effect(() => {
		api
			.GET('/api/backtests/strategies')
			.then(unwrap)
			.then((found) => {
				strategies = found;
				if (!found.some((s) => s.name === name)) name = found[0]?.name ?? '';
			})
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)));
	});

	const strategy = $derived(strategies.find((s) => s.name === name) ?? null);
	const fields = $derived(strategy ? fieldsOf(strategy.parameters) : []);

	/** Fill the form from the strategy's defaults, and the address when it names this strategy. */
	$effect(() => {
		const params = page.url.searchParams;
		const fromUrl = params.get('strategy') === name;
		const next: Record<string, FormValue> = {};
		for (const f of fields) next[f.name] = initial(f, fromUrl ? params.getAll(f.name) : undefined);
		values = next;
		problems = {};
		submitError = '';
	});

	async function submit(event: SubmitEvent) {
		event.preventDefault();
		if (!strategy) return;
		submitting = true;
		problems = {};
		submitError = '';
		const result = await api.POST('/api/backtests', {
			body: { strategy: strategy.name, params: paramsOf(fields, values) }
		});
		submitting = false;
		if (result.data) {
			void goto(`/backtests/${result.data.id}`);
			return;
		}
		const detail = (result.error as { detail?: unknown } | undefined)?.detail;
		if (Array.isArray(detail)) {
			for (const d of detail as { loc?: unknown[]; msg?: string }[]) {
				const first = d.loc?.[0];
				const field = typeof first === 'string' ? first : '';
				if (fields.some((f) => f.name === field)) problems[field] = d.msg ?? 'invalid';
				else submitError = d.msg ?? 'invalid parameters';
			}
		} else
			submitError = `${result.response.status} ${typeof detail === 'string' ? detail : result.response.statusText}`;
	}

	function toggleChoice(f: Field, option: string) {
		const current = (values[f.name] as string[]) ?? [];
		values[f.name] = current.includes(option)
			? current.filter((o) => o !== option)
			: [...current, option];
	}

	function optionLabel(option: string): string {
		return option.replace(/_/g, ' ');
	}

	const control =
		'h-9 w-full rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50 aria-invalid:border-destructive';
	const chip =
		'rounded-full border px-2.5 py-0.5 text-xs transition-colors hover:bg-muted aria-pressed:border-foreground aria-pressed:bg-foreground aria-pressed:text-background';
</script>

<svelte:head><title>New backtest · carney</title></svelte:head>

{#snippet input(f: Field)}
	<div class="space-y-1">
		{#if f.kind === 'boolean'}
			<label class="flex items-center gap-2 text-sm">
				<input
					type="checkbox"
					checked={values[f.name] === true}
					onchange={(e) => (values[f.name] = e.currentTarget.checked)}
				/>
				{f.label}
			</label>
		{:else if f.kind === 'choices'}
			<span class="text-sm font-medium">{f.label}</span>
			<div class="flex flex-wrap gap-1.5" role="group" aria-label={f.label}>
				{#each f.options as option (option)}
					<button
						type="button"
						class={chip}
						aria-pressed={((values[f.name] as string[]) ?? []).includes(option)}
						onclick={() => toggleChoice(f, option)}
					>
						{optionLabel(option)}
					</button>
				{/each}
			</div>
		{:else}
			<label class="block space-y-1">
				<span class="text-sm font-medium">
					{f.label}{#if f.required}<span class="text-destructive"> *</span>{/if}
				</span>
				{#if f.kind === 'choice'}
					<select
						class={control}
						value={values[f.name]}
						aria-invalid={!!problems[f.name]}
						onchange={(e) => (values[f.name] = e.currentTarget.value)}
					>
						{#if f.nullable}<option value="">—</option>{/if}
						{#each f.options as option (option)}
							<option value={option}>{optionLabel(option)}</option>
						{/each}
					</select>
				{:else}
					<input
						class={control}
						type={f.kind === 'date'
							? 'date'
							: f.kind === 'number' || f.kind === 'integer'
								? 'number'
								: 'text'}
						step={f.kind === 'integer' ? 1 : 'any'}
						min={f.min}
						max={f.max}
						required={f.required}
						placeholder={f.kind === 'list' ? 'comma-separated' : f.nullable ? 'none' : ''}
						value={values[f.name] as string}
						aria-invalid={!!problems[f.name]}
						oninput={(e) => (values[f.name] = e.currentTarget.value)}
					/>
				{/if}
			</label>
		{/if}
		{#if problems[f.name]}
			<p class="text-xs text-destructive">{problems[f.name]}</p>
		{/if}
		{#if f.help}
			<p class="text-xs text-muted-foreground">{f.help}</p>
		{/if}
	</div>
{/snippet}

<div class="max-w-4xl space-y-6">
	<header class="space-y-2">
		<a href="/backtests" class="text-sm text-muted-foreground hover:underline">← Backtests</a>
		<h1 class="text-2xl font-semibold tracking-tight">New backtest</h1>
		<p class="text-sm text-muted-foreground">
			Every run is kept, and the number of variants you try is shown next to each result: the best
			of many tries is likely luck. Choose the holdout split before you look at results.
		</p>
		<Disclaimer />
	</header>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load the strategies: {error}</p>
	{:else if !strategies.length}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else}
		<form class="space-y-6" onsubmit={submit}>
			<label class="block max-w-md space-y-1">
				<span class="text-sm font-medium">Strategy</span>
				<select class={control} bind:value={name}>
					{#each strategies as s (s.name)}
						<option value={s.name}>{s.title}</option>
					{/each}
				</select>
			</label>
			{#if strategy}
				<p class="max-w-3xl text-sm text-muted-foreground">{strategy.description}</p>

				<fieldset class="space-y-3 rounded-lg border p-4">
					<legend class="px-1 text-sm font-semibold">Strategy</legend>
					<div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
						{#each fields.filter((f) => !f.common) as f (f.name)}
							{@render input(f)}
						{/each}
					</div>
				</fieldset>

				<fieldset class="space-y-3 rounded-lg border p-4">
					<legend class="px-1 text-sm font-semibold">Period, money and costs</legend>
					<div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
						{#each fields.filter((f) => f.common) as f (f.name)}
							{@render input(f)}
						{/each}
					</div>
				</fieldset>

				{#if submitError}
					<p class="text-sm text-destructive" role="alert">{submitError}</p>
				{/if}
				<button
					type="submit"
					class="rounded-md bg-foreground px-4 py-2 text-sm text-background hover:opacity-90 disabled:opacity-50"
					disabled={submitting}
				>
					{submitting ? 'Queuing…' : 'Run backtest'}
				</button>
				<p class="text-xs text-muted-foreground">
					Runs go to the worker’s queue (<code>make worker</code> must be running) and carry on if you
					leave the page.
				</p>
			{/if}
		</form>
	{/if}
</div>

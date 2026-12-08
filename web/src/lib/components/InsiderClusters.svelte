<script lang="ts">
	/** Insider clusters (AN-1, UI-7): companies where several insiders, or the CEO or CFO, bought
	 * in the open market within a window, dated by the filing that completed the cluster. */
	import { api, unwrap } from '#lib/api/client.js';
	import type { ClusterPage, ClusterQuery, ClusterRow } from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { dateTime, day, integer, money, moneyExact } from '#lib/format.js';

	const PAGE = 100;
	const TRIGGERS: Record<string, string> = {
		insiders: 'Insiders',
		ceo_cfo: 'CEO/CFO',
		both: 'Both'
	};

	let since = $state('');
	let until = $state('');
	let minInsiders = $state<number | null>(null);
	let minValue = $state<number | null>(null);
	let windowDays = $state<number | null>(null);
	let chiefValue = $state<number | null>(null);
	let includePlanned = $state(false);
	let includeTenPercent = $state(false);
	let offset = $state(0);
	let result = $state<ClusterPage | null>(null);
	let error = $state('');
	let loading = $state(false);
	let open = $state<Record<string, boolean>>({});
	let request = 0;

	const query = $derived<ClusterQuery>({
		since: since || null,
		until: until || null,
		min_insiders: minInsiders,
		min_value: minValue,
		window_days: windowDays,
		ceo_cfo_value: chiefValue,
		include_planned: includePlanned || null,
		include_ten_percent: includeTenPercent || null
	});

	$effect(() => {
		const params = { ...query, offset, limit: PAGE };
		const mine = ++request;
		loading = true;
		api
			.GET('/api/screeners/insider-clusters', { params: { query: params } })
			.then(unwrap)
			.then((found) => {
				if (mine !== request) return;
				result = found;
				error = '';
			})
			.catch((e: unknown) => {
				if (mine === request) error = e instanceof Error ? e.message : String(e);
			})
			.finally(() => {
				if (mine === request) loading = false;
			});
	});

	function encode(params: Record<string, string | number | boolean | null | undefined>): string {
		const pairs: string[] = [];
		for (const [key, value] of Object.entries(params)) {
			if (value === null || value === undefined || value === '') continue;
			pairs.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
		}
		return pairs.join('&');
	}

	const csvHref = $derived(`/api/screeners/insider-clusters.csv?${encode(query)}`);

	/** The new-backtest form, filled in with this rule. */
	const backtestHref = $derived.by(() => {
		const rule = result?.rule;
		if (!rule) return '/backtests/new?strategy=insider_cluster';
		return `/backtests/new?${encode({
			strategy: 'insider_cluster',
			min_insiders: rule.min_insiders,
			min_value: rule.min_value,
			window_days: rule.window_days,
			ceo_cfo_value: rule.ceo_cfo_value,
			include_planned: rule.include_planned,
			include_ten_percent: rule.include_ten_percent
		})}`;
	});

	function numberOrNull(value: string): number | null {
		const n = Number(value);
		return value.trim() === '' || !Number.isFinite(n) ? null : n;
	}

	function reset() {
		offset = 0;
	}

	function rowKey(r: ClusterRow): string {
		return `${r.issuer.cik}|${r.public_date}`;
	}

	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const button =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:pointer-events-none disabled:opacity-50';
</script>

<section class="space-y-3">
	<div class="flex flex-wrap items-end gap-3 text-sm">
		<label class="flex flex-col gap-1">
			<span class="text-muted-foreground">Completed from</span>
			<input
				type="date"
				class={control}
				value={since || result?.since || ''}
				onchange={(e) => {
					since = e.currentTarget.value;
					reset();
				}}
			/>
		</label>
		<label class="flex flex-col gap-1">
			<span class="text-muted-foreground">to</span>
			<input
				type="date"
				class={control}
				value={until || result?.until || ''}
				onchange={(e) => {
					until = e.currentTarget.value;
					reset();
				}}
			/>
		</label>
		<label class="flex flex-col gap-1" title="Distinct insiders buying in the window">
			<span class="text-muted-foreground">Insiders</span>
			<input
				type="number"
				min="1"
				max="50"
				class="{control} w-20"
				placeholder={String(result?.rule.min_insiders ?? '')}
				onchange={(e) => {
					minInsiders = numberOrNull(e.currentTarget.value);
					reset();
				}}
			/>
		</label>
		<label class="flex flex-col gap-1" title="Dollars they bought together in the window">
			<span class="text-muted-foreground">Bought at least ($)</span>
			<input
				type="number"
				min="0"
				step="10000"
				class="{control} w-32"
				placeholder={String(result?.rule.min_value ?? '')}
				onchange={(e) => {
					minValue = numberOrNull(e.currentTarget.value);
					reset();
				}}
			/>
		</label>
		<label class="flex flex-col gap-1" title="Days, by the filings' public dates">
			<span class="text-muted-foreground">Within (days)</span>
			<input
				type="number"
				min="1"
				max="365"
				class="{control} w-20"
				placeholder={String(result?.rule.window_days ?? '')}
				onchange={(e) => {
					windowDays = numberOrNull(e.currentTarget.value);
					reset();
				}}
			/>
		</label>
		<label
			class="flex flex-col gap-1"
			title="Or one CEO or CFO buying at least this much in the window; 0 turns this off"
		>
			<span class="text-muted-foreground">Or CEO/CFO ($)</span>
			<input
				type="number"
				min="0"
				step="10000"
				class="{control} w-32"
				placeholder={String(result?.rule.ceo_cfo_value ?? '')}
				onchange={(e) => {
					chiefValue = numberOrNull(e.currentTarget.value);
					reset();
				}}
			/>
		</label>
		<label class="flex items-center gap-1.5">
			<input type="checkbox" bind:checked={includePlanned} onchange={reset} />
			<span>Count 10b5-1 trades</span>
		</label>
		<label class="flex items-center gap-1.5">
			<input type="checkbox" bind:checked={includeTenPercent} onchange={reset} />
			<span>Count 10%-only holders</span>
		</label>
	</div>

	<div class="flex flex-wrap items-center gap-3 text-sm">
		<span class="text-muted-foreground">
			{result ? `${integer(result.total)} clusters` : ''}{loading ? ' · loading…' : ''}
		</span>
		<a href={backtestHref} class="underline">Backtest this rule</a>
		<a href={csvHref} class="ml-auto underline" download>Download CSV</a>
	</div>

	<p class="text-xs text-muted-foreground">
		Open-market purchases of shares from the current version of each filing. Windows run by public
		date, and a cluster is dated by the filing that completed it, so it was known then. A company
		can't cluster again until the window has passed. A filing's value counts once, however many
		owners are on it.
	</p>

	{#if error}
		<p class="text-sm text-destructive" role="alert">Could not load: {error}</p>
	{/if}

	<div class={loading && result ? 'opacity-60 transition-opacity' : ''}>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head title="Public date of the filing that completed the cluster">
						Public
					</Table.Head>
					<Table.Head>Company</Table.Head>
					<Table.Head title="Enough insiders and dollars, a CEO or CFO, or both">
						Trigger
					</Table.Head>
					<Table.Head class="text-right" title="Distinct insiders buying in the window">
						Insiders
					</Table.Head>
					<Table.Head class="text-right" title="Dollars bought in the window">Bought</Table.Head>
					<Table.Head title="The window's first public date">Since</Table.Head>
					<Table.Head>Filings</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each result?.items ?? [] as r (rowKey(r))}
					{@const key = rowKey(r)}
					<Table.Row class="align-top">
						<Table.Cell class="tabular whitespace-nowrap" title={dateTime(r.accepted_at)}>
							{day(r.public_date)}
						</Table.Cell>
						<Table.Cell class="max-w-xs whitespace-normal">
							{#if r.issuer.ticker}<span class="font-semibold">{r.issuer.ticker}</span>{/if}
							<a href="/company/{r.issuer.cik}" class="hover:underline">{r.issuer.name}</a>
							{#if r.chiefs.length}
								<div class="text-xs text-muted-foreground">CEO/CFO: {r.chiefs.join(', ')}</div>
							{/if}
						</Table.Cell>
						<Table.Cell>{TRIGGERS[r.trigger] ?? r.trigger}</Table.Cell>
						<Table.Cell class="tabular text-right">{integer(r.insiders)}</Table.Cell>
						<Table.Cell class="tabular text-right text-buy" title={moneyExact(r.value)}>
							{money(r.value)}
						</Table.Cell>
						<Table.Cell class="tabular whitespace-nowrap">{day(r.first_date)}</Table.Cell>
						<Table.Cell class="whitespace-normal">
							<button
								type="button"
								class="text-sm underline"
								aria-expanded={!!open[key]}
								onclick={() => (open[key] = !open[key])}
							>
								{r.filings.length} filing{r.filings.length === 1 ? '' : 's'}
							</button>
							{#if open[key]}
								<ul class="mt-1 space-y-1 text-xs">
									{#each r.filings as f (f.accession)}
										<li>
											<span class="tabular">{day(f.public_date)}</span>
											{#if f.url}
												<a href={f.url} class="underline" target="_blank" rel="noreferrer">
													{f.accession}
												</a>
											{:else}
												{f.accession}
											{/if}
											· {money(f.value)} ·
											{#each f.buyers as b, i (b.filer_cik)}
												{i ? ', ' : ''}<a href="/insider/{b.filer_cik}" class="hover:underline">
													{b.name}
												</a>{#if b.officer_title}
													<span class="text-muted-foreground"> ({b.officer_title})</span>{/if}
											{/each}
										</li>
									{/each}
								</ul>
							{/if}
						</Table.Cell>
					</Table.Row>
				{:else}
					<Table.Row>
						<Table.Cell colspan={7} class="py-6 text-center text-muted-foreground">
							{loading ? 'Loading…' : 'No clusters in this period.'}
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</div>

	{#if result && result.total > PAGE}
		<div class="flex items-center gap-3 text-sm">
			<button
				type="button"
				class={button}
				disabled={offset === 0}
				onclick={() => (offset = Math.max(0, offset - PAGE))}
			>
				Previous
			</button>
			<span class="text-muted-foreground">
				{integer(offset + 1)}–{integer(Math.min(offset + PAGE, result.total))} of {integer(
					result.total
				)}
			</span>
			<button
				type="button"
				class={button}
				disabled={offset + PAGE >= result.total}
				onclick={() => (offset += PAGE)}
			>
				Next
			</button>
		</div>
	{/if}
</section>

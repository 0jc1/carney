<script lang="ts">
	import { api, unwrap } from '#lib/api/client.js';
	import type { CongressAsset, CongressAssetQuery, CusipOverrideBody } from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { day, integer } from '#lib/format.js';

	type View = NonNullable<CongressAssetQuery['view']>;
	const VIEWS: Record<View, string> = {
		review: 'Needs review',
		all: 'All',
		overrides: 'Overrides'
	};
	const STATUS: Record<string, string> = {
		pending: 'not mapped yet',
		mapped: 'ticker',
		not_security: 'not a listed security',
		unresolved: 'unresolved'
	};
	const METHOD: Record<string, string> = {
		stated_ticker: 'stated ticker',
		ticker_history: 'ticker, from the company’s filings',
		name: 'by name',
		class: 'by asset type',
		override: 'override'
	};
	const PAGE = 50;

	let view = $state<View>('review');
	let q = $state('');
	let offset = $state(0);
	let items = $state<CongressAsset[]>([]);
	let total = $state(0);
	let error = $state('');
	let loading = $state(false);
	let editing = $state<string | null>(null);
	let form = $state({ ticker: '', issuer_cik: '', no_security: false, note: '' });
	let formError = $state('');
	let request = 0;

	async function load() {
		const mine = ++request;
		loading = true;
		try {
			const page = unwrap(
				await api.GET('/api/congress/assets', {
					params: { query: { view, q: q.trim() || null, offset, limit: PAGE } }
				})
			);
			if (mine !== request) return;
			items = page.items;
			total = page.total;
			error = '';
		} catch (e) {
			if (mine === request) error = e instanceof Error ? e.message : String(e);
		} finally {
			if (mine === request) loading = false;
		}
	}

	$effect(() => {
		void [view, q, offset];
		void load();
	});

	function edit(item: CongressAsset) {
		editing = item.asset_key;
		formError = '';
		const o = item.override;
		form = {
			ticker: o?.ticker ?? item.ticker ?? '',
			issuer_cik: o?.issuer_cik ?? item.issuer?.cik ?? '',
			no_security: o?.no_security ?? item.status === 'not_security',
			note: o?.note ?? ''
		};
	}

	function replace(found: CongressAsset) {
		items = items.map((item) => (item.asset_key === found.asset_key ? found : item));
	}

	async function save(asset_key: string) {
		const body: CusipOverrideBody = form.no_security
			? { no_security: true, note: form.note || null }
			: {
					ticker: form.ticker.trim() || null,
					issuer_cik: form.issuer_cik.trim() || null,
					no_security: false,
					note: form.note || null
				};
		const result = await api.PUT('/api/congress/assets/{asset_key}/override', {
			params: { path: { asset_key } },
			body
		});
		if (!result.data) {
			const detail = (result.error as { detail?: unknown } | undefined)?.detail;
			formError = Array.isArray(detail)
				? detail.map((d: { msg?: string }) => d.msg ?? '').join('; ')
				: typeof detail === 'string'
					? detail
					: `could not save (${result.response.status})`;
			return;
		}
		replace(result.data);
		editing = null;
	}

	async function removeOverride(asset_key: string) {
		const result = await api.DELETE('/api/congress/assets/{asset_key}/override', {
			params: { path: { asset_key } }
		});
		if (result.data) replace(result.data);
	}

	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const button =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:pointer-events-none disabled:opacity-50';
</script>

<div class="space-y-4">
	<p class="max-w-3xl text-sm text-muted-foreground">
		Reports name assets in words, sometimes with a ticker. carney checks a stated ticker against
		SEC’s list of companies and the tickers in their filings, else matches the name; Treasuries,
		bonds and crypto are not listed securities. Review the ones it couldn’t map or isn’t sure of,
		the most reported first: an override is applied at once and kept through later runs.
	</p>

	<div class="flex flex-wrap items-center gap-3 text-sm">
		<div class="flex gap-1" role="group" aria-label="Which mappings">
			{#each Object.entries(VIEWS) as [value, label] (value)}
				<button
					type="button"
					class="{button} {view === value ? 'bg-muted font-medium' : ''}"
					aria-pressed={view === value}
					onclick={() => {
						view = value as View;
						offset = 0;
					}}
				>
					{label}
				</button>
			{/each}
		</div>
		<input
			type="search"
			class="{control} w-64"
			placeholder="Ticker or name"
			bind:value={q}
			oninput={() => (offset = 0)}
		/>
		<span class="text-muted-foreground">
			{integer(total)} assets{loading ? ' · loading…' : ''}
		</span>
	</div>

	{#if error}<p class="text-sm text-destructive" role="alert">Could not load: {error}</p>{/if}

	<Table.Root>
		<Table.Header>
			<Table.Row>
				<Table.Head>Asset as reported</Table.Head>
				<Table.Head class="text-right" title="Rows reporting it">Rows</Table.Head>
				<Table.Head>Latest trade</Table.Head>
				<Table.Head>Mapping</Table.Head>
				<Table.Head></Table.Head>
			</Table.Row>
		</Table.Header>
		<Table.Body>
			{#each items as item (item.asset_key)}
				<Table.Row class="align-top">
					<Table.Cell class="max-w-md whitespace-normal">
						<div>{item.asset_text ?? item.asset_key}</div>
						<div class="text-xs text-muted-foreground">
							{item.asset_class ?? ''}{item.stated_ticker ? ` · states ${item.stated_ticker}` : ''}
						</div>
					</Table.Cell>
					<Table.Cell class="tabular text-right">{integer(item.rows)}</Table.Cell>
					<Table.Cell class="tabular">{day(item.last_txn_date)}</Table.Cell>
					<Table.Cell class="max-w-sm whitespace-normal">
						<div>
							{#if item.ticker}<span class="font-semibold">{item.ticker}</span>{:else}<span
									class="text-muted-foreground"
								>
									{STATUS[item.status] ?? item.status}
								</span>{/if}
							{#if item.issuer}
								· <a href="/company/{item.issuer.cik}" class="hover:underline">
									{item.issuer.name}
								</a>
							{/if}
						</div>
						<div class="text-xs text-muted-foreground">
							{item.method ? (METHOD[item.method] ?? item.method) : ''}{item.confidence
								? `, ${item.confidence} confidence`
								: ''}
							{#if item.ticker && !item.linked}· no prices linked{/if}
						</div>
						{#if item.note}<div class="text-xs text-estimate">{item.note}</div>{/if}
					</Table.Cell>
					<Table.Cell class="text-right whitespace-nowrap">
						<button type="button" class="text-xs underline" onclick={() => edit(item)}>
							{item.override ? 'Change override' : 'Override'}
						</button>
						{#if item.override}
							<button
								type="button"
								class="ml-2 text-xs underline"
								onclick={() => removeOverride(item.asset_key)}
							>
								Remove
							</button>
						{/if}
					</Table.Cell>
				</Table.Row>
				{#if editing === item.asset_key}
					<Table.Row>
						<Table.Cell colspan={5}>
							<form
								class="flex flex-wrap items-center gap-2 text-sm"
								onsubmit={(e) => {
									e.preventDefault();
									void save(item.asset_key);
								}}
							>
								<label class="flex items-center gap-1">
									Ticker
									<input
										class="{control} w-24"
										bind:value={form.ticker}
										disabled={form.no_security}
									/>
								</label>
								<label
									class="flex items-center gap-1"
									title="The company's CIK, when the ticker doesn't say which company it is"
								>
									CIK
									<input
										class="{control} w-28"
										inputmode="numeric"
										bind:value={form.issuer_cik}
										disabled={form.no_security}
									/>
								</label>
								<label class="flex items-center gap-1.5">
									<input type="checkbox" bind:checked={form.no_security} /> not a listed security
								</label>
								<label class="flex items-center gap-1">
									Note <input class="{control} w-56" bind:value={form.note} maxlength="500" />
								</label>
								<button type="submit" class={button}>Save</button>
								<button type="button" class="text-xs underline" onclick={() => (editing = null)}>
									Cancel
								</button>
								{#if formError}<span class="text-destructive" role="alert">{formError}</span>{/if}
							</form>
						</Table.Cell>
					</Table.Row>
				{/if}
			{:else}
				<Table.Row>
					<Table.Cell colspan={5} class="text-muted-foreground">
						{view === 'review' ? 'Nothing to review.' : 'No assets match.'}
					</Table.Cell>
				</Table.Row>
			{/each}
		</Table.Body>
	</Table.Root>

	{#if total > PAGE}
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
				{integer(offset + 1)}–{integer(Math.min(offset + PAGE, total))} of {integer(total)}
			</span>
			<button
				type="button"
				class={button}
				disabled={offset + PAGE >= total}
				onclick={() => (offset += PAGE)}
			>
				Next
			</button>
		</div>
	{/if}
</div>

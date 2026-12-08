<script lang="ts">
	import { api, unwrap } from '#lib/api/client.js';
	import type { CusipMapping, CusipOverrideBody, CusipQuery } from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { day, integer, money } from '#lib/format.js';

	type View = NonNullable<CusipQuery['view']>;
	const VIEWS: Record<View, string> = {
		review: 'Needs review',
		all: 'All',
		overrides: 'Overrides'
	};
	const STATUS: Record<string, string> = {
		pending: 'not looked up yet',
		mapped: 'ticker',
		unlisted: 'unlisted',
		not_found: 'not found',
		invalid: 'invalid CUSIP'
	};
	const PAGE = 50;

	let view = $state<View>('review');
	let q = $state('');
	let offset = $state(0);
	let items = $state<CusipMapping[]>([]);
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
				await api.GET('/api/cusips', {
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

	function edit(item: CusipMapping) {
		editing = item.cusip;
		formError = '';
		const o = item.override;
		form = {
			ticker: o?.ticker ?? item.ticker ?? '',
			issuer_cik: o?.issuer_cik ?? item.issuer?.cik ?? '',
			no_security: o?.no_security ?? false,
			note: o?.note ?? ''
		};
	}

	function replace(found: CusipMapping) {
		items = items.map((item) => (item.cusip === found.cusip ? found : item));
	}

	async function save(cusip: string) {
		const body: CusipOverrideBody = form.no_security
			? { no_security: true, note: form.note || null }
			: {
					ticker: form.ticker.trim() || null,
					issuer_cik: form.issuer_cik.trim() || null,
					no_security: false,
					note: form.note || null
				};
		const result = await api.PUT('/api/cusips/{cusip}/override', {
			params: { path: { cusip } },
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

	async function removeOverride(cusip: string) {
		const result = await api.DELETE('/api/cusips/{cusip}/override', {
			params: { path: { cusip } }
		});
		if (result.data) replace(result.data);
	}

	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const button =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:pointer-events-none disabled:opacity-50';
</script>

<svelte:head><title>CUSIP mappings · carney</title></svelte:head>

<div class="space-y-6">
	<div class="space-y-1">
		<p class="text-sm">
			<a href="/status" class="text-muted-foreground hover:underline">Status</a>
		</p>
		<h1 class="text-2xl font-semibold tracking-tight">CUSIP mappings</h1>
		<p class="max-w-3xl text-sm text-muted-foreground">
			13F filings name securities by CUSIP. carney maps each to a ticker and a company with
			OpenFIGI, then by name. Review the ones it couldn't map or isn't sure of, most valuable first,
			and set the mapping by hand: an override is applied at once and kept through later mapping
			runs.
		</p>
	</div>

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
			placeholder="CUSIP, ticker or name"
			bind:value={q}
			oninput={() => (offset = 0)}
		/>
		<span class="text-muted-foreground">
			{integer(total)} CUSIPs{loading ? ' · loading…' : ''}
		</span>
	</div>

	{#if error}<p class="text-sm text-destructive" role="alert">Could not load: {error}</p>{/if}

	<Table.Root>
		<Table.Header>
			<Table.Row>
				<Table.Head>CUSIP</Table.Head>
				<Table.Head>Security</Table.Head>
				<Table.Head
					class="text-right"
					title="Long value held in the latest quarter it was held (period of report)"
				>
					Value
				</Table.Head>
				<Table.Head class="text-right">Holders</Table.Head>
				<Table.Head>Mapping</Table.Head>
				<Table.Head></Table.Head>
			</Table.Row>
		</Table.Header>
		<Table.Body>
			{#each items as item (item.cusip)}
				<Table.Row class="align-top">
					<Table.Cell class="tabular">{item.cusip}</Table.Cell>
					<Table.Cell class="max-w-sm whitespace-normal">
						<div>{item.name ?? item.list_name ?? '—'}</div>
						<div class="text-xs text-muted-foreground">
							{item.title_of_class ?? item.list_class ?? ''}
							{#if item.list_name && item.list_name !== item.name}
								· SEC list: {item.list_name}
							{/if}
							{#if item.figi_name}· OpenFIGI: {item.figi_name}{/if}
						</div>
						<div class="text-xs text-muted-foreground">
							held {day(item.first_quarter)} to {day(item.last_quarter)}
						</div>
					</Table.Cell>
					<Table.Cell class="tabular text-right">{money(item.value)}</Table.Cell>
					<Table.Cell class="tabular text-right">{integer(item.holders)}</Table.Cell>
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
							{item.source ?? ''}{item.confidence ? `, ${item.confidence} confidence` : ''}
							{#if item.ticker && !item.linked}· no prices linked{/if}
							{#if item.security_type}· {item.security_type}{/if}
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
								onclick={() => removeOverride(item.cusip)}
							>
								Remove
							</button>
						{/if}
					</Table.Cell>
				</Table.Row>
				{#if editing === item.cusip}
					<Table.Row>
						<Table.Cell colspan={6}>
							<form
								class="flex flex-wrap items-center gap-2 text-sm"
								onsubmit={(e) => {
									e.preventDefault();
									void save(item.cusip);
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
					<Table.Cell colspan={6} class="text-muted-foreground">
						{view === 'review' ? 'Nothing to review.' : 'No CUSIPs match.'}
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

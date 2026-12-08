<script lang="ts">
	import { page } from '$app/state';
	import { api, unwrap } from '#lib/api/client.js';
	import type { CongressDocumentDetail, CongressRow, CongressRowBody } from '#lib/api/types.js';
	import RowForm from '#lib/components/congress/RowForm.svelte';
	import * as Table from '#lib/components/ui/table/index.js';
	import { day, integer, range, rangeExact } from '#lib/format.js';

	const OWNERS: Record<string, string> = {
		self: 'Self',
		spouse: 'Spouse',
		joint: 'Joint',
		dependent: 'Child'
	};
	const TYPES: Record<string, string> = {
		purchase: 'Purchase',
		sale: 'Sale',
		partial_sale: 'Partial sale',
		exchange: 'Exchange'
	};
	const STATUS: Record<string, string> = {
		parsed: 'Read from the document',
		unparsed: 'Not read',
		failed: 'Could not be read'
	};
	const FLAGS: Record<string, string> = {
		trade_after_filing: 'dated after the report was filed',
		notified_before_trade: 'notified before the trade date'
	};

	type Source = 'house' | 'senate';
	let detail = $state<CongressDocumentDetail | null>(null);
	let error = $state('');
	/** Which form is open: a new row, a correction of a parsed row, or an edit of a manual row. */
	let open = $state<{ kind: 'add' } | { kind: 'correct' | 'edit'; row: CongressRow } | null>(null);

	const source = $derived((page.params.source ?? 'house') as Source);
	const docId = $derived(page.params.docid ?? '');
	const path = $derived({ source, doc_id: docId });

	$effect(() => {
		const params = { path: { source, doc_id: docId } };
		detail = null;
		error = '';
		open = null;
		api
			.GET('/api/congress/documents/{source}/{doc_id}', { params })
			.then(unwrap)
			.then((found) => (detail = found))
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)));
	});

	/** Field errors from a 422, by field name. */
	function fieldErrors(problem: unknown, status: number): Record<string, string> {
		const detail = (problem as { detail?: unknown } | undefined)?.detail;
		if (Array.isArray(detail)) {
			const found: Record<string, string> = {};
			for (const d of detail as { loc?: (string | number)[]; msg?: string }[]) {
				found[String(d.loc?.at(-1) ?? 'form')] = d.msg ?? 'invalid';
			}
			return found;
		}
		return { form: typeof detail === 'string' ? detail : `could not save (${status})` };
	}

	async function save(body: CongressRowBody): Promise<Record<string, string> | null> {
		const result =
			open?.kind === 'edit'
				? await api.PUT('/api/congress/documents/{source}/{doc_id}/rows/{row_id}', {
						params: { path: { ...path, row_id: open.row.id } },
						body
					})
				: await api.POST('/api/congress/documents/{source}/{doc_id}/rows', {
						params: { path },
						body
					});
		if (!result.data) return fieldErrors(result.error, result.response.status);
		detail = result.data;
		open = null;
		return null;
	}

	async function hide(row: CongressRow, hidden: boolean) {
		const result = await api.PUT('/api/congress/documents/{source}/{doc_id}/rows/{row_id}/hidden', {
			params: { path: { ...path, row_id: row.id } },
			body: { hidden }
		});
		if (result.data) detail = result.data;
	}

	async function remove(row: CongressRow) {
		if (!confirm(`Delete row ${row.row_no} entered by hand?`)) return;
		const result = await api.DELETE('/api/congress/documents/{source}/{doc_id}/rows/{row_id}', {
			params: { path: { ...path, row_id: row.id } }
		});
		if (result.data) detail = result.data;
	}

	/** Why a row doesn't count, if it doesn't. */
	function standing(row: CongressRow, rows: CongressRow[]): string {
		if (row.current) return '';
		if (row.hidden) return 'hidden';
		if (row.method !== 'manual' && rows.some((r) => r.corrects_row_no === row.row_no))
			return 'corrected';
		if (row.superseded_by_id) return 'amended later';
		return 'not counted';
	}

	const button = 'text-xs underline';
</script>

<svelte:head><title>Report {docId} · carney</title></svelte:head>

{#if error}
	<p class="text-sm text-destructive" role="alert">
		{error.startsWith('404') ? `No ${source} report ${docId} is loaded.` : error}
	</p>
{:else if !detail}
	<p class="text-sm text-muted-foreground">Loading…</p>
{:else}
	{@const d = detail}
	<div class="space-y-6">
		<header class="space-y-1">
			<p class="text-sm">
				<a href="/status/congress?tab=documents" class="text-muted-foreground hover:underline">
					Congress reports
				</a>
			</p>
			<h1 class="text-2xl font-semibold tracking-tight">
				{d.politician.name}: periodic transaction report
			</h1>
			<p class="text-sm text-muted-foreground">
				{d.source === 'house' ? 'House' : 'Senate'} report {d.doc_id} · filed {day(d.filed_date)}
				{#if d.state_dst}· {d.state_dst}{/if}
				{#if d.filer_name !== d.politician.name}· filed as {d.filer_name}{/if}
				{#if d.url}
					·
					<a href={d.url} target="_blank" rel="noopener noreferrer" class="underline">
						original ↗
					</a>
				{/if}
			</p>
			<p class="text-sm">
				<span class={d.parse_status === 'parsed' ? '' : 'text-estimate'}>
					{STATUS[d.parse_status] ?? d.parse_status}
				</span>
				{#if d.unparsed_reason}({d.unparsed_reason}){/if}
				· {d.kind === 'paper' ? 'filed on paper' : 'filed electronically'}
				{#if d.pages}· {integer(d.pages)} {d.pages === 1 ? 'page' : 'pages'}{/if}
				· {integer(d.txn_count)} rows read, {integer(d.manual_rows)} entered by hand
			</p>
		</header>

		{#if d.parse_status !== 'parsed' && d.manual_rows === 0}
			<p class="max-w-3xl rounded-md border border-estimate/40 p-3 text-sm">
				carney couldn't read this report's rows. Open the original and enter them below: they are
				kept when the report is read again.
			</p>
		{/if}

		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>#</Table.Head>
					<Table.Head>Owner</Table.Head>
					<Table.Head>Asset</Table.Head>
					<Table.Head>Type</Table.Head>
					<Table.Head>Traded</Table.Head>
					<Table.Head class="text-right">Amount</Table.Head>
					<Table.Head class="text-right" title="Days from the trade to the filing">Lag</Table.Head>
					<Table.Head></Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each d.rows as row (row.id)}
					{@const why = standing(row, d.rows)}
					<Table.Row class="align-top {why ? 'text-muted-foreground' : ''}">
						<Table.Cell class="tabular whitespace-nowrap">
							{row.row_no}{#if row.method === 'manual'}
								<span class="ml-1 text-xs" title="Entered by hand">
									✎{#if row.corrects_row_no}&nbsp;for {row.corrects_row_no}{/if}
								</span>
							{/if}
						</Table.Cell>
						<Table.Cell>{OWNERS[row.owner] ?? row.owner}</Table.Cell>
						<Table.Cell class="max-w-md min-w-56 whitespace-normal">
							<div class={why ? 'line-through' : ''}>{row.asset_text}</div>
							<div class="text-xs text-muted-foreground">
								{row.asset_class}
								{#if row.ticker}
									·
									{#if row.issuer}
										<a href="/company/{row.issuer.cik}" class="hover:underline">{row.ticker}</a>
									{:else}{row.ticker}{/if}
								{/if}
								{#if row.filing_status === 'amended'}· amended{/if}
								{#if why}· {why}{/if}
							</div>
							{#if row.description}
								<div class="line-clamp-2 text-xs text-muted-foreground" title={row.description}>
									{row.description}
								</div>
							{/if}
							{#if row.comment}
								<div class="line-clamp-2 text-xs text-muted-foreground" title={row.comment}>
									{row.comment}
								</div>
							{/if}
							{#each row.flags as flag (flag)}
								<div class="text-xs text-estimate">{FLAGS[flag] ?? flag}</div>
							{/each}
						</Table.Cell>
						<Table.Cell>{TYPES[row.txn_type] ?? row.txn_type}</Table.Cell>
						<Table.Cell class="tabular whitespace-nowrap">{day(row.txn_date)}</Table.Cell>
						<Table.Cell
							class="tabular text-right whitespace-nowrap text-estimate"
							title={rangeExact(row.amount_low, row.amount_high)}
						>
							{range(row.amount_low, row.amount_high)}
						</Table.Cell>
						<Table.Cell class="tabular text-right whitespace-nowrap">
							{integer(row.lag_days)}d
							{#if row.late}
								<span
									class="ml-1 rounded bg-sell/15 px-1 text-xs text-sell"
									title="Reported after the deadline (congress.late_days)"
								>
									late
								</span>
							{/if}
						</Table.Cell>
						<Table.Cell class="text-right whitespace-nowrap">
							{#if row.method === 'manual'}
								<button type="button" class={button} onclick={() => (open = { kind: 'edit', row })}>
									Edit
								</button>
								<button type="button" class="{button} ml-2" onclick={() => remove(row)}>
									Delete
								</button>
							{:else}
								{#if !d.rows.some((r) => r.corrects_row_no === row.row_no)}
									<button
										type="button"
										class={button}
										onclick={() => (open = { kind: 'correct', row })}
									>
										Correct
									</button>
								{/if}
								<button type="button" class="{button} ml-2" onclick={() => hide(row, !row.hidden)}>
									{row.hidden ? 'Show' : 'Hide'}
								</button>
							{/if}
						</Table.Cell>
					</Table.Row>
					{#if open && open.kind !== 'add' && open.row.id === row.id}
						<Table.Row>
							<Table.Cell colspan={8} class="bg-muted/40">
								<RowForm
									initial={row}
									corrects={open.kind === 'correct' ? row.row_no : row.corrects_row_no}
									submitLabel={open.kind === 'correct' ? 'Save correction' : 'Save'}
									onsubmit={save}
									oncancel={() => (open = null)}
								/>
							</Table.Cell>
						</Table.Row>
					{/if}
				{:else}
					<Table.Row>
						<Table.Cell colspan={8} class="text-muted-foreground">No rows yet.</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>

		<section class="space-y-3">
			{#if open?.kind === 'add'}
				<h2 class="text-lg font-semibold">Enter a row</h2>
				<RowForm onsubmit={save} oncancel={() => (open = null)} />
			{:else}
				<button
					type="button"
					class="rounded-md border px-3 py-1.5 text-sm hover:bg-muted"
					onclick={() => (open = { kind: 'add' })}
				>
					Enter a row by hand
				</button>
			{/if}
		</section>
	</div>
{/if}

<script lang="ts">
	/** Reporting relationships: a company's insiders, or an insider's companies. */
	import type { Relationship, TradeTotals } from '#lib/api/types.js';
	import DataTable from '#lib/components/DataTable.svelte';
	import type { Column } from '#lib/components/data-table.js';
	import { day, money, moneyExact, roleText } from '#lib/format.js';

	let {
		rows,
		show,
		filename
	}: { rows: Relationship[]; show: 'insider' | 'company'; filename: string } = $props();

	const columns: Column<Relationship>[] = $derived([
		show === 'insider'
			? {
					id: 'name',
					label: 'Insider',
					value: (r: Relationship) => r.filer.name,
					cell: insiderCell
				}
			: {
					id: 'name',
					label: 'Company',
					value: (r: Relationship) => r.issuer.name,
					cell: companyCell,
					csv: (r: Relationship) =>
						`${r.issuer.name}${r.issuer.ticker ? ` (${r.issuer.ticker})` : ''}`
				},
		{ id: 'roles', label: 'Roles (latest filing)', value: (r: Relationship) => roleText(r.roles) },
		{ id: 'filings', label: 'Filings', value: (r: Relationship) => r.filings, align: 'right' },
		{
			id: 'first',
			label: 'First',
			value: (r: Relationship) => r.first_public_date,
			class: 'hidden md:table-cell'
		},
		{ id: 'last', label: 'Latest', value: (r: Relationship) => r.last_public_date },
		{
			id: 'bought',
			label: 'Bought',
			value: (r: Relationship) => r.buys.value ?? (r.buys.trades ? 0 : null),
			cell: boughtCell,
			csv: (r: Relationship) => r.buys.value,
			align: 'right'
		},
		{
			id: 'sold',
			label: 'Sold',
			value: (r: Relationship) => r.sells.value ?? (r.sells.trades ? 0 : null),
			cell: soldCell,
			csv: (r: Relationship) => r.sells.value,
			align: 'right'
		}
	]);
</script>

{#snippet insiderCell(r: Relationship)}
	<a href="/insider/{r.filer.cik}" class="hover:underline">{r.filer.name}</a>
{/snippet}

{#snippet companyCell(r: Relationship)}
	<a href="/company/{r.issuer.cik}" class="hover:underline">{r.issuer.name}</a>
	{#if r.issuer.ticker}<span class="ml-1 text-xs text-muted-foreground">
			{r.issuer.ticker}
		</span>{/if}
{/snippet}

{#snippet totals(t: TradeTotals, tone: string)}
	{#if t.trades}
		<span class={tone} title={moneyExact(t.value)}>{money(t.value)}</span>
		<span class="block text-xs text-muted-foreground">
			{t.trades} trade{t.trades === 1 ? '' : 's'}{t.planned ? `, ${t.planned} planned` : ''} · last
			{day(t.last_date)}
		</span>
	{:else}
		<span class="text-muted-foreground">—</span>
	{/if}
{/snippet}

{#snippet boughtCell(r: Relationship)}{@render totals(r.buys, 'text-buy')}{/snippet}
{#snippet soldCell(r: Relationship)}{@render totals(r.sells, 'text-sell')}{/snippet}

<DataTable
	{rows}
	{columns}
	{filename}
	sort={{ id: 'last', descending: true }}
	empty="No reporting relationships loaded."
/>
<p class="text-xs text-muted-foreground">
	Bought and sold: open-market purchases and sales over all loaded history. “Planned”: made under a
	Rule 10b5-1 plan.
</p>

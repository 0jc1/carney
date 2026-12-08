<script lang="ts" generics="T">
	/** A fully loaded table, sortable, filterable and exportable to CSV in the browser (UI-8). */
	import { compareValues, type Column } from '#lib/components/data-table.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { download, toCsv } from '#lib/csv.js';

	let {
		rows,
		columns,
		filename,
		empty = 'Nothing to show.',
		sort: initialSort = null,
		filterPlaceholder = 'Filter…',
		limit = null
	}: {
		rows: T[];
		columns: Column<T>[];
		filename: string;
		empty?: string;
		sort?: { id: string; descending: boolean } | null;
		filterPlaceholder?: string;
		/** Show this many rows until "Show all" (sorting, filtering and CSV still use every row). */
		limit?: number | null;
	} = $props();

	let all = $state(false);

	let filter = $state('');
	// The initial sort is only a starting point; the user's choice wins afterwards.
	// svelte-ignore state_referenced_locally
	let sortId = $state(initialSort?.id ?? null);
	// svelte-ignore state_referenced_locally
	let descending = $state(initialSort?.descending ?? true);

	const visible = $derived.by(() => {
		const needle = filter.trim().toLowerCase();
		const list = needle
			? rows.filter((row) =>
					columns.some((c) =>
						String(c.value(row) ?? '')
							.toLowerCase()
							.includes(needle)
					)
				)
			: rows.slice();
		const column = columns.find((c) => c.id === sortId);
		if (column) list.sort((a, b) => compareValues(column.value(a), column.value(b), descending));
		return list;
	});
	const shown = $derived(limit !== null && !all ? visible.slice(0, limit) : visible);

	function sortBy(column: Column<T>) {
		if (column.id === sortId) descending = !descending;
		else {
			sortId = column.id;
			descending = true;
		}
	}

	function exportCsv() {
		download(
			filename,
			toCsv(
				columns.map((c) => c.label),
				visible.map((row) => columns.map((c) => (c.csv ?? c.value)(row)))
			)
		);
	}
</script>

<div class="space-y-2">
	{#if rows.length > 5}
		<input
			bind:value={filter}
			type="search"
			placeholder={filterPlaceholder}
			aria-label="Filter rows"
			class="h-8 w-full max-w-xs rounded-md border bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
		/>
	{/if}
	<Table.Root>
		<Table.Header>
			<Table.Row>
				{#each columns as column (column.id)}
					<Table.Head
						class="{column.align === 'right' ? 'text-right' : ''} {column.class ?? ''}"
						aria-sort={column.id === sortId ? (descending ? 'descending' : 'ascending') : 'none'}
					>
						{#if column.sortable === false}
							{column.label}
						{:else}
							<button
								type="button"
								class="font-medium hover:underline"
								onclick={() => sortBy(column)}
							>
								{column.label}{column.id === sortId ? (descending ? ' ↓' : ' ↑') : ''}
							</button>
						{/if}
					</Table.Head>
				{/each}
			</Table.Row>
		</Table.Header>
		<Table.Body>
			{#each shown as row, index (index)}
				<Table.Row>
					{#each columns as column (column.id)}
						<Table.Cell
							class="{column.align === 'right' ? 'tabular text-right' : ''} {column.class ?? ''}"
						>
							{#if column.cell}
								{@render column.cell(row)}
							{:else}
								{column.value(row) ?? '—'}
							{/if}
						</Table.Cell>
					{/each}
				</Table.Row>
			{:else}
				<Table.Row>
					<Table.Cell colspan={columns.length} class="py-6 text-center text-muted-foreground">
						{filter ? 'No rows match the filter.' : empty}
					</Table.Cell>
				</Table.Row>
			{/each}
		</Table.Body>
	</Table.Root>
	{#if rows.length}
		<div class="flex items-center gap-3 text-sm text-muted-foreground">
			<span>
				{shown.length < visible.length ? `${shown.length} shown of ` : ''}{visible.length} of {rows.length}
			</span>
			{#if shown.length < visible.length}
				<button type="button" class="underline hover:text-foreground" onclick={() => (all = true)}>
					Show all
				</button>
			{/if}
			<button type="button" class="ml-auto underline hover:text-foreground" onclick={exportCsv}>
				Download CSV
			</button>
		</div>
	{/if}
</div>

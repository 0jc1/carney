<script lang="ts">
	import { api, unwrap } from '#lib/api/client.js';
	import type { CongressDocument, CongressDocumentQuery } from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { memberHref } from '#lib/congress.js';
	import { day, integer } from '#lib/format.js';

	type View = NonNullable<CongressDocumentQuery['view']>;
	const VIEWS: Record<View, string> = {
		open: 'To enter',
		unparsed: 'Scans',
		failed: 'Failed',
		all: 'All'
	};
	const STATUS: Record<string, string> = {
		parsed: 'read',
		unparsed: 'not read',
		failed: 'could not be read'
	};
	const PAGE = 50;

	let view = $state<View>('open');
	let q = $state('');
	let offset = $state(0);
	let items = $state<CongressDocument[]>([]);
	let total = $state(0);
	let error = $state('');
	let loading = $state(false);
	let request = 0;

	async function load() {
		const mine = ++request;
		loading = true;
		try {
			const page = unwrap(
				await api.GET('/api/congress/documents', {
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

	const control =
		'h-8 rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50';
	const button =
		'rounded-md border px-3 py-1.5 text-sm hover:bg-muted disabled:pointer-events-none disabled:opacity-50';
</script>

<div class="space-y-4">
	<p class="max-w-3xl text-sm text-muted-foreground">
		Reports filed on paper are scans: carney lists them, with a link to the original, but can't read
		their rows. Reports it couldn't read for another reason are listed too. Open one to enter its
		rows by hand; they are kept when the report is read again.
	</p>

	<div class="flex flex-wrap items-center gap-3 text-sm">
		<div class="flex gap-1" role="group" aria-label="Which reports">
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
			placeholder="Member or report number"
			bind:value={q}
			oninput={() => (offset = 0)}
		/>
		<span class="text-muted-foreground">
			{integer(total)} reports{loading ? ' · loading…' : ''}
		</span>
	</div>

	{#if error}<p class="text-sm text-destructive" role="alert">Could not load: {error}</p>{/if}

	<Table.Root>
		<Table.Header>
			<Table.Row>
				<Table.Head>Filed</Table.Head>
				<Table.Head>Member</Table.Head>
				<Table.Head>Report</Table.Head>
				<Table.Head>Read</Table.Head>
				<Table.Head class="text-right">Rows</Table.Head>
				<Table.Head></Table.Head>
			</Table.Row>
		</Table.Header>
		<Table.Body>
			{#each items as item (`${item.source}:${item.doc_id}`)}
				<Table.Row class="align-top">
					<Table.Cell class="tabular whitespace-nowrap">{day(item.filed_date)}</Table.Cell>
					<Table.Cell>
						<a href={memberHref(item.politician)} class="hover:underline">{item.politician.name}</a>
						<div class="text-xs text-muted-foreground">
							{item.source === 'house' ? 'House' : 'Senate'}{item.state_dst
								? ` · ${item.state_dst}`
								: ''}
						</div>
					</Table.Cell>
					<Table.Cell class="tabular">
						<a href="/congress/{item.source}/{item.doc_id}" class="underline">{item.doc_id}</a>
						{#if item.url}
							<a
								href={item.url}
								target="_blank"
								rel="noopener noreferrer"
								class="ml-2 text-xs text-muted-foreground underline"
							>
								original ↗
							</a>
						{/if}
					</Table.Cell>
					<Table.Cell class="max-w-xs whitespace-normal">
						<div class={item.parse_status === 'parsed' ? '' : 'text-estimate'}>
							{STATUS[item.parse_status] ?? item.parse_status}
						</div>
						<div class="text-xs text-muted-foreground">
							{item.unparsed_reason ?? ''}{item.pages
								? `${item.unparsed_reason ? ' · ' : ''}${item.pages} ${item.pages === 1 ? 'page' : 'pages'}`
								: ''}
						</div>
					</Table.Cell>
					<Table.Cell class="tabular text-right whitespace-nowrap">
						{integer(item.txn_count)}{#if item.manual_rows}
							<span class="text-muted-foreground"> + {integer(item.manual_rows)} by hand</span>
						{/if}
					</Table.Cell>
					<Table.Cell class="text-right whitespace-nowrap">
						<a href="/congress/{item.source}/{item.doc_id}" class="text-xs underline">
							{item.parse_status === 'parsed' ? 'Open' : 'Enter rows'}
						</a>
					</Table.Cell>
				</Table.Row>
			{:else}
				<Table.Row>
					<Table.Cell colspan={6} class="text-muted-foreground">
						{view === 'open' ? 'Nothing to enter.' : 'No reports match.'}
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

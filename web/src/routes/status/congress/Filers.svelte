<script lang="ts">
	/** Report filers matched to no member: say who each is, and their reports move there. */
	import { api, unwrap } from '#lib/api/client.js';
	import type { SearchResults, UnmatchedFiler } from '#lib/api/types.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import { chamberLabel, memberHref, seat } from '#lib/congress.js';
	import { day, integer } from '#lib/format.js';

	type Member = SearchResults['members'][number];

	let items = $state<UnmatchedFiler[] | null>(null);
	let error = $state('');
	let message = $state('');
	/** The filer being linked, what was typed, and the members it finds. */
	let linking = $state<number | null>(null);
	let query = $state('');
	let found = $state<Member[]>([]);
	let linkError = $state('');

	function load() {
		api
			.GET('/api/congress/filers')
			.then(unwrap)
			.then((list) => (items = list))
			.catch((e: unknown) => (error = e instanceof Error ? e.message : String(e)));
	}
	load();

	function start(filer: UnmatchedFiler) {
		linking = filer.politician.id;
		query = filer.politician.name.split(/\s+/).at(-1) ?? '';
		linkError = '';
		message = '';
		search();
	}

	let request = 0;
	function search() {
		const mine = ++request;
		const q = query.trim();
		if (!q) {
			found = [];
			return;
		}
		api
			.GET('/api/search', { params: { query: { q, limit: 8 } } })
			.then(unwrap)
			.then((r) => {
				if (mine === request) found = r.members.filter((m) => m.bioguide_id);
			})
			.catch(() => {
				if (mine === request) found = [];
			});
	}

	async function link(filer: UnmatchedFiler, member: Member) {
		if (!member.bioguide_id) return;
		const result = await api.POST('/api/congress/filers/{filer_id}/link', {
			params: { path: { filer_id: filer.politician.id } },
			body: { member: member.bioguide_id }
		});
		if (!result.data) {
			linkError = `Could not link (${result.response.status})`;
			return;
		}
		message = `${filer.politician.name}: ${integer(result.data.moved)} report${result.data.moved === 1 ? '' : 's'} moved to ${result.data.member.name}.`;
		linking = null;
		load();
	}
</script>

<div class="space-y-4">
	<p class="max-w-3xl text-sm text-muted-foreground">
		Report filers whose name, state and district matched no member of Congress. Link one to a
		member: their reports and rows move there, and later reports filed under this name follow.
	</p>
	{#if message}<p class="text-sm" role="status">{message}</p>{/if}

	{#if error}
		<p class="text-sm text-destructive" role="alert">{error}</p>
	{:else if !items}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{:else if items.length === 0}
		<p class="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
			Every report filer is matched to a member.
		</p>
	{:else}
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Filed as</Table.Head>
					<Table.Head class="text-right">Reports</Table.Head>
					<Table.Head>Latest</Table.Head>
					<Table.Head></Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each items as filer (filer.politician.id)}
					<Table.Row class="align-top">
						<Table.Cell>
							<a href={memberHref(filer.politician)} class="hover:underline">
								{filer.politician.name}
							</a>
							<div class="text-xs text-muted-foreground">
								{chamberLabel(filer.politician.chamber)}
								{#if seat(filer.politician)}· {seat(filer.politician)}{/if}
							</div>
						</Table.Cell>
						<Table.Cell class="tabular text-right">{integer(filer.reports)}</Table.Cell>
						<Table.Cell class="tabular whitespace-nowrap">{day(filer.latest_filed)}</Table.Cell>
						<Table.Cell class="w-full max-w-md">
							{#if linking === filer.politician.id}
								<div class="space-y-2">
									<input
										bind:value={query}
										oninput={search}
										type="search"
										placeholder="Member name or Bioguide ID"
										aria-label="Find the member"
										class="h-8 w-full rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
									/>
									<ul class="space-y-1">
										{#each found as m (m.id)}
											<li class="flex items-baseline gap-2 text-sm">
												<button type="button" class="underline" onclick={() => link(filer, m)}>
													Link to {m.name}
												</button>
												<span class="text-xs text-muted-foreground">
													{seat(m)} · {m.bioguide_id}{m.current ? '' : ' · former'}
												</span>
											</li>
										{:else}
											<li class="text-xs text-muted-foreground">No members found.</li>
										{/each}
									</ul>
									{#if linkError}<p class="text-xs text-destructive">{linkError}</p>{/if}
									<button type="button" class="text-xs underline" onclick={() => (linking = null)}>
										Cancel
									</button>
								</div>
							{:else}
								<button type="button" class="text-xs underline" onclick={() => start(filer)}>
									Link to a member…
								</button>
							{/if}
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	{/if}
</div>

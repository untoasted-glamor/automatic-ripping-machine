<script lang="ts">
	import JobTrackRow from '../JobTrackRow.svelte';
	import type { ComponentProps } from 'svelte';

	let props: ComponentProps<typeof JobTrackRow> = $props();
</script>

<!-- JobTrackRow is a <tbody> of its own. -->
<table>
	<JobTrackRow {...props} />
</table>

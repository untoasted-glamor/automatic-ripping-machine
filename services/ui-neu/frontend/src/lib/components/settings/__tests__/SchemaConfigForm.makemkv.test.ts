import { describe, it, expect, vi, afterEach } from 'vitest';
import { renderComponent, screen, fireEvent, cleanup, waitFor } from '$lib/test-utils';
import SchemaConfigForm from '../SchemaConfigForm.svelte';
import type { SettingsGroup } from '$lib/types/api.gen';

// The MakeMKV key widget inside the form: the form fills its values after the
// widget mounts, so a saved key must still open on "I have a purchased key",
// and choosing the beta key must reach the save as a cleared key.

const saveArmConfig = vi.fn((_config: Record<string, unknown>) => Promise.resolve({ success: true }));
vi.mock('$lib/api/settings', () => ({
	saveArmConfig: (config: Record<string, unknown>) => saveArmConfig(config),
	checkApiKey: vi.fn()
}));
vi.mock('$lib/api/drives', () => ({ fetchDrives: () => Promise.resolve([]) }));
vi.mock('$lib/api/config', () => ({
	fetchConfigView: () => Promise.resolve({ makemkv_key_valid: null }),
	HIDDEN_SECRET: '<hidden>'
}));

const GROUP: SettingsGroup = {
	name: 'Keys',
	fields: [
		{
			key: 'makemkv_key',
			group: 'Keys',
			tier: 'secret',
			label: 'MakeMKV key',
			help: '',
			type: 'string',
			editable: true,
			enum_values: null,
			widget: 'makemkv_key'
		}
	]
};

afterEach(() => {
	cleanup();
	vi.clearAllMocks();
});

describe('SchemaConfigForm MakeMKV key', () => {
	it('opens a saved key on the purchased key option', async () => {
		renderComponent(SchemaConfigForm, { props: { group: GROUP, config: { makemkv_key: '<hidden>' } } });
		await waitFor(() => expect(screen.getByRole('radio', { name: /purchased key/i })).toBeChecked());
	});

	it('saves the beta key choice as a cleared key, and keeps it cleared', async () => {
		renderComponent(SchemaConfigForm, { props: { group: GROUP, config: { makemkv_key: '<hidden>' } } });
		await fireEvent.click(await screen.findByRole('radio', { name: /free beta key/i }));
		await fireEvent.click(screen.getByRole('button', { name: /^save/i }));
		await waitFor(() => expect(saveArmConfig).toHaveBeenCalledWith({ makemkv_key: null }));
		await fireEvent.click(screen.getByRole('radio', { name: /purchased key/i }));
		expect(screen.queryByText('Saved', { selector: '.chip' })).toBeNull();
	});
});

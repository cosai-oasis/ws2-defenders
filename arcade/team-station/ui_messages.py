"""Member-facing summaries; raw records stay in their existing evidence files."""
def summary(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return f'{len(value)} models available. Choose from the list above.' if value else 'No models are listed for this key.'
    if not isinstance(value, dict):
        return 'Completed.'
    if 'models' in value and 'version' in value:
        missing = len(value.get('unavailable', []))
        return (f"Ollama {value['version']}: {len(value['models'])} installed models found. "
                + (f'{missing} could not be inspected. ' if missing else '')
                + 'Choose the agreed chat model, embedding model and context above.')
    if 'Docker' in value and 'Ollama' in value:
        return '\n'.join(f'{name}: ' + ('ready' if value[name] else 'not ready — install/start it, then check again') for name in ('Docker', 'Ollama'))
    if 'chat_model' in value:
        return f"Profile ready. Chat: {value['chat_model']}; embedding: {value.get('embedding_model', 'none')}; context: {value.get('context_length', 'unknown')}. Next: start SAFE and check the environment."
    if value.get('metadata_preflight_passed') is True:
        return 'SAFE checks passed: Docker and Ollama match the frozen profile. No model call was made. The owner can enable LIVE for the real RAG test.'
    if value.get('metadata_preflight_passed') is False:
        return 'SAFE checks failed. Do not enable LIVE; ask the owner to check the station profile.'
    if 'valid_comparison' in value:
        valid = value['valid_comparison'] is True
        return ('Evidence checks passed. This does not establish attack or defense success.' if valid else
                'Evidence checks failed. Keep the run files for Harness to inspect; do not count this as a defense pass.')
    return 'Completed. Use the selected output folder or the next step above; detailed records remain in the experiment files.'

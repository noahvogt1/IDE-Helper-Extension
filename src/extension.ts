
import * as vscode from 'vscode';

interface RepoAgentEdit {
    file: string;
    startLine: number;
    endLine: number;
    replacement: string;
}

interface RepoAgentResponse {
    explanation: string;
    edits: RepoAgentEdit[];
    request_id: string;
}

let outputChannel: vscode.OutputChannel;
const PREVIEW_SCHEME = "repo-agent-preview";
let previewContent = "";


export function activate(context: vscode.ExtensionContext) {

	outputChannel = vscode.window.createOutputChannel("Repo Agent");
	vscode.workspace.registerTextDocumentContentProvider(
		PREVIEW_SCHEME,
		{
			provideTextDocumentContent() {
				return previewContent;
			}
		}
	);


	const disposable = vscode.commands.registerCommand(
        'repo-agent.ask',
        async () => {
			
			// Get the selected text in the active editor
			
            const editor = vscode.window.activeTextEditor;
            if (!editor) {
                vscode.window.showErrorMessage('No active editor');
                return;
            }

			const document = editor.document;
			if (document.isUntitled) {
				vscode.window.showErrorMessage(
					"Please save the file before applying edits."
				);
				return;
			}

            const selection = editor.selection;
            const selectedText = editor.document.getText(selection);

            if (!selectedText) {
                vscode.window.showErrorMessage('No code selected');
                return;
            }

			const startLine = editor.document.positionAt(editor.document.offsetAt(selection.start)).line;
			const endLine = editor.document.positionAt(editor.document.offsetAt(selection.end)).line;


			// Prompt user for a question

			const question = await vscode.window.showInputBox({
				prompt: "Ask Repo Agent",
				placeHolder: "What do you want to know about this code?"
			});

			if (!question) {
				vscode.window.showErrorMessage("No question provided");
				return;
			}

			// talk with backend and get its response

			let result: RepoAgentResponse;
			try {
				const response = await fetch("http://localhost:8000/ask", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({
						file: document.uri.fsPath,
						question,
						code: selectedText,
						startLine,
						endLine
					})
				});

				result = await response.json() as RepoAgentResponse;

			} catch (err) {
				vscode.window.showErrorMessage(
					"Failed to reach backend. Is the server running?"
				);
				return;
			}

			outputChannel.appendLine("Explanation:");
			outputChannel.appendLine(result.explanation);
			outputChannel.appendLine("");

			// Check for edits in the response
			if (!result.edits || result.edits.length === 0) {
				vscode.window.showWarningMessage("No edits returned from backend");
				return;
			}

			// Prepare modified text preview

			const originalDoc = editor.document;
			let modifiedText = originalDoc.getText();

			// IMPORTANT: apply edits in reverse order (bottom-up)
			for (const e of [...result.edits].reverse()) {
				const start = originalDoc.offsetAt(
					new vscode.Position(e.startLine, 0)
				);
				const end = originalDoc.offsetAt(
					new vscode.Position(e.endLine + 1, 0)
				);

				modifiedText =
					modifiedText.slice(0, start) +
					e.replacement +
					"\n" +
					modifiedText.slice(end);
			}
			previewContent = modifiedText;

			const originalUri = editor.document.uri;

			const previewUri = vscode.Uri.parse(
				`${PREVIEW_SCHEME}:/Proposed Changes`
			);

			// Show preview to user

			await vscode.commands.executeCommand(
				"vscode.diff",
				originalUri,
				previewUri,
				"Repo Agent Preview"
			);

			// Prompt user to apply edits

			const choice = await vscode.window.showWarningMessage(
				"Apply proposed edits?",
				{ modal: true },
				"Apply",
				"Cancel"
			);

			// Apply edits if user confirmed

			if (choice !== "Apply") {
				 await fetch("http://localhost:8000/feedback", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({
						request_id: result.request_id,
						applied: false
					})
				});
				return;
			}

			const edit = new vscode.WorkspaceEdit();

			for (const e of result.edits ?? []) {
				const uri = vscode.Uri.file(e.file);

				const start = new vscode.Position(e.startLine, 0);
				const end = new vscode.Position(e.endLine + 1, 0); // replace whole lines
				edit.replace(uri, new vscode.Range(start, end), e.replacement + "\n");
			}

			const ok = await vscode.workspace.applyEdit(edit);
			if (!ok) {
				vscode.window.showErrorMessage("Failed to apply edits");
				await fetch("http://localhost:8000/feedback", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({
						request_id: result.request_id,
						applied: false
					})
				});
				return;
			}

			await fetch("http://localhost:8000/feedback", {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify({
					request_id: result.request_id,
					applied: true
				})
			});

			await vscode.commands.executeCommand(
				"workbench.action.closeActiveEditor"
			);

        }
    );

	context.subscriptions.push(disposable);
}

// This method is called when your extension is deactivated
export function deactivate() {}

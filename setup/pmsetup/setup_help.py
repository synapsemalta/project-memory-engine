# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Short end-user steps shown inside setup; external references are optional."""

HELP = {
    'codex': ('Connect Codex', '''# Finish your Codex connection

1. Tick your projects and click **Install / update**. Finish ongoing work and close the selected apps if setup asks; it continues automatically when their connections stop.
2. On **What's left**, click **Allow Project Memory**. Setup asks Codex to save your choice and checks the result; **What runs?** lists every automatic check first.
3. Start a new Codex chat in each updated project. Updated projects do not need an activation prompt. If you connected Codex without choosing projects, click **Copy Codex prompt** and paste it into a new chat in your project.

## Recommended approval setting — Mac and Windows

1. Open your project chat in Codex.
2. Click the **permissions control below the message box**. It may currently say **Ask for approval**, **Full access** or **Approve for me**.
3. Choose **Approve for me**. Codex reviews eligible routine approvals for you and may still ask about actions it considers unsafe.

Choose **Approval settings** below for a drawing of this menu. If the option is unavailable, your app version, account or organisation may limit it. Project Memory's ordinary search works with your current permission mode; this setting is a convenience, not a search requirement. Hook approval remains separate.

## Already see a hooks icon in Codex?

The small hooks icon below the message box may have a yellow dot. Click it to open **Review hooks**. Expand the entries and check that they refer to Project Memory. Use **Allow selected**, or **Allow all** if every displayed entry belongs to Project Memory. This is Codex's own approval screen; no terminal is needed.

## How to tell it worked

What's left ticks off **Allow Project Memory in Codex** only after Codex confirms trust. Your project chat checks whether the hooks actually run. Permission, project activation and successful execution are separate checks.

If setup says your organisation blocks hooks, keep that policy and ask your administrator. If definitions changed, choose **Check again** and review the new entries.

[Optional technical reference](https://learn.chatgpt.com/docs/hooks)
'''),
    'claude-code': ('Connect Claude Code', '''# Finish your Claude Code connection

1. Open Claude Code in the project you want to use. If it was already open during installation, restart that session after its current work finishes.
2. If Setup updated this project, no prompt is needed. If you connected Claude Code without choosing projects, click **Copy Claude Code prompt** on What's left and paste the complete text into that project's conversation. It inspects the existing memory before changing anything.
3. Review any project access or permission request shown by Claude Code.

Using Claude desktop? **Approval settings** below shows the **Automatically approve (Auto)** menu with a picture. That picture is for Claude desktop/Cowork; a Claude Code terminal has its own permission controls. Changing modes is optional for Project Memory's saved-memory search.

## Check the automatic hooks

In a Claude Code terminal session, type **/hooks** at the Claude Code prompt, not at the ordinary shell prompt. Look for Project Memory's commands under the chat-start, message, after-tool and before-compaction events. Setup has already written the definitions; do not create another copy.

If they are missing, restart the session and check again. A message saying only managed hooks may run means your administrator controls this setting. Keep the policy and ask them for access.

Return to setup's **Diagnostics** to check recent calls. A listed hook is not proof it executed; the project activation chat checks that separately.

## Claude Code saving

Claude Code cannot prove to Project Memory which chat a memory call comes from, so Setup asks you instead. Setup turns **Claude Code saving** on for the projects it sets up for Claude Code: Claude Code then saves progress, task records and proposals there without asking. Decisions and rules still need your OK. Without it, Claude Code can search memory and keep checkpoints but cannot save records. Turn it off for a project with **Claude Code saving…** on the first screen or **Change…** on What's left. A project you switched off stays off.

[Optional technical reference](https://code.claude.com/docs/en/hooks-guide)
'''),
    'cowork': ('Connect Claude Cowork', '''# Finish your Cowork connection

1. Click **Show plugin ZIP** in setup. Keep that folder open.
2. Open Claude, select **Cowork**, then open **Customize → Plugins**. Use its custom-plugin upload option and select **project-memory-cowork.zip** from the folder setup opened.
3. Connect the project folder you want to use and review Claude's access prompts.
4. Return to Setup and click **Done** on the plugin step. Start a new Cowork task with the project folder; if it does not connect by itself, click **Copy Cowork prompt** and paste it in.

## Cowork saving

Setup turns **Cowork saving** on for the projects it sets up for Cowork: Cowork then saves checkpoints, progress and task records there without asking. Decisions and rules still need your OK. Turn it off for a project with **Cowork saving…** on the first screen or **Change…** on What's left. A project you switched off stays off.

## Choose routine approvals — Mac and Windows

Click the mode control below Claude's message box and choose **Automatically approve (Auto)**. Claude checks actions as it works and may still ask you when needed. Choose **Approval settings** below for the illustrated steps. This is optional; your organisation may limit the available modes. App versions can show **Auto** and **Manual** as the labels.

## About automatic hooks and local search

Cowork has its own plugin and execution environment. The Codex hook permission step does not apply to it. Finding Claude Desktop or verifying search on this computer does not prove that Cowork can reach the same files or local service.

The activation chat must report whether project access, memory commands and local search work there. If something is unavailable, keep it marked pending and save the diagnostic details. Do not delete the project's memory or install duplicate hooks to clear the warning.

If custom-plugin upload is unavailable, your account or organisation may restrict it. Ask your administrator about the plugin.

[Optional plugin instructions](https://support.claude.com/en/articles/13837440-use-plugins-in-claude)
'''),
}

APPROVAL_HELP = {
    'codex': {
        'window_title': 'Codex approval settings',
        'heading': 'Use Approve for me',
        'subtitle': 'Codex on Mac and Windows',
        'intro': 'Let Codex review eligible routine approvals while you work.',
        'steps': (
            '1. Open your project chat. Click the permissions control below the message box.',
            '2. Choose Approve for me. The current label may say Ask for approval or Full access.',
        ),
        'image': 'codex-approve-for-me.png',
        'alt': 'Codex permissions menu with Approve for me selected',
        'caption': 'A drawing: the real menu looks different and may change with the app version. Mac and Windows have the same setting.',
        'note': 'This setting is optional for Project Memory search and does not replace hook approval. If it is missing, your account or organisation may limit it.',
    },
    'claude': {
        'window_title': 'Claude desktop approval settings',
        'heading': 'Use Automatically approve',
        'subtitle': 'Claude desktop / Cowork on Mac and Windows',
        'intro': 'Claude checks actions as it works and can still ask you when needed.',
        'steps': (
            '1. Open your project conversation in Claude desktop. Click the mode control below the message box.',
            '2. Choose Automatically approve. Some app versions label this option Auto.',
        ),
        'image': 'claude-automatically-approve.png',
        'alt': 'Claude desktop mode menu with Automatically approve selected and the Auto control below the message box',
        'caption': 'A drawing: the real menu looks different and may change with the app version.',
        'note': 'This desktop setting is optional. Your organisation may limit available modes. Claude Code in a terminal has its own permission controls. Project access, hooks and connection checks still need to pass.',
    },
}

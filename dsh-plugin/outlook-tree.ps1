$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
$app = New-Object -ComObject Outlook.Application
$ns = $app.GetNamespace('MAPI')
$form = New-Object Windows.Forms.Form
$form.Text = '本地记忆 · Outlook 授权'
$form.Size = [Drawing.Size]::new(620,560)
$form.MinimumSize = [Drawing.Size]::new(470,380)
$form.StartPosition = 'CenterScreen'
$tree = New-Object Windows.Forms.TreeView
$tree.CheckBoxes = $true
$tree.Dock = 'Fill'
$tree.HideSelection = $false
$header = New-Object Windows.Forms.Label
$header.Dock = 'Top'
$header.Height = 52
$header.Text = "勾选要读取的邮件文件夹（最多 20 个，不含子目录）。`r`n确认后将替换原授权，允许按需查询，并按已确认范围初始化。"
$footer = New-Object Windows.Forms.FlowLayoutPanel
$footer.Dock = 'Bottom'
$footer.Height = 44
$footer.FlowDirection = 'RightToLeft'
$ok = New-Object Windows.Forms.Button
$ok.AutoSize = $true
$ok.Text = '授权并初始化'
$ok.Enabled = $false
$cancel = New-Object Windows.Forms.Button
$cancel.Text = '取消'
$cancel.DialogResult = 'Cancel'
$form.CancelButton = $cancel
$footer.Controls.AddRange(@($ok,$cancel))
$form.Controls.AddRange(@($tree,$header,$footer))
$chosen = @{}
function Add-Folders($nodes, $folders, $root) {
    foreach ($folder in $folders) {
        $node = $nodes.Add([string]$folder.Name)
        $node.Tag = @{folder=$folder; allowed=(!$root -and $folder.DefaultItemType -eq 0)}
        if (!$node.Tag.allowed) { $node.ForeColor = [Drawing.Color]::Gray }
        if ($root -or $folder.Folders.Count -gt 0) { [void]$node.Nodes.Add('…') }
    }
}
Add-Folders $tree.Nodes $ns.Folders $true
$tree.add_BeforeExpand({
    param($sender,$eventArgs)
    $node = $eventArgs.Node
    if ($node.Nodes.Count -eq 1 -and !$node.Nodes[0].Tag) {
        $node.Nodes.Clear()
        try { Add-Folders $node.Nodes $node.Tag.folder.Folders $false }
        catch { [void][Windows.Forms.MessageBox]::Show('部分目录无法加载，请检查 Outlook 连接或权限。') }
    }
})
$tree.add_BeforeCheck({
    param($sender,$eventArgs)
    $node = $eventArgs.Node
    if (!$node.Tag.allowed -or (!$node.Checked -and $chosen.Count -ge 20)) { $eventArgs.Cancel = $true }
})
$tree.add_AfterCheck({
    param($sender,$eventArgs)
    $node = $eventArgs.Node
    if ($node.Checked) { $chosen[$node] = $node.Tag.folder } else { $chosen.Remove($node) }
    $ok.Enabled = $chosen.Count -gt 0
    $ok.Text = "授权并初始化（$($chosen.Count)）"
})
$ok.add_Click({ $form.DialogResult = 'OK' })
$form.add_Shown({ $form.Activate() })
if ($form.ShowDialog() -eq 'OK') {
    $rows = @(foreach ($folder in $chosen.Values) {
        if ($folder.DefaultItemType -ne 0) { throw 'Invalid folder type' }
        ,@([string]$folder.FolderPath,[string]$folder.StoreID,[string]$folder.EntryID)
    })
    ConvertTo-Json -InputObject $rows -Compress
}
$form.Dispose()

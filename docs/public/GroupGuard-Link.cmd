@echo off
setlocal
set "GROUPGUARD_LAUNCHER=%~f0"
set "GROUPGUARD_LINK_MODE=Menu"
if /i "%~1"=="uninstall" set "GROUPGUARD_LINK_MODE=Uninstall"
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -Command "$p=$env:GROUPGUARD_LAUNCHER; $s=[IO.File]::ReadAllText($p); & ([scriptblock]::Create($s.Substring($s.IndexOf('# GroupGuard Link for '+'Windows')))) -Launcher $p -Mode $env:GROUPGUARD_LINK_MODE"
pause
exit /b
# GroupGuard Link for Windows 10/11. Works with Windows PowerShell 5.1 and PowerShell 7.
# The model host uses its own SSH identity. No cloud administrator credentials are needed.
param([ValidateSet('Menu','Run','Stop','Setup','Status','Uninstall','SelfTest')][string]$Mode='Menu',[string]$Launcher='')
$ErrorActionPreference='Stop'
$utf8=New-Object System.Text.UTF8Encoding($false)
$folder=Join-Path $env:LOCALAPPDATA 'GroupGuardLink'
$source=if($Launcher){$Launcher}else{$PSCommandPath}
$installed=Join-Path $folder 'GroupGuard-Link.ps1'
$key=Join-Path $folder 'id_ed25519'
$pins=Join-Path $folder 'known_hosts'
$config=Join-Path $folder 'link.json'
$statusFile=Join-Path $folder 'status.txt'
$ssh=Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'
$ps=Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$startupKey='HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$runName='GroupGuardOllamaLink'
function Get-LinkArguments {
    return ('-F none -T -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none -o ClearAllForwardings=yes '+
        '-o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o HostKeyAlgorithms=ssh-ed25519 -o GlobalKnownHostsFile=none '+
        '-o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o LogLevel=ERROR '+
        '-o UserKnownHostsFile=known_hosts -i "'+$key+'"')
}
$workerArgs='-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "'+$installed+'" -Mode Run'
$startupCommand='"'+$ps+'" '+$workerArgs
function Protect-LinkKey($path) {
    $sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl=New-Object Security.AccessControl.FileSecurity
    if([IO.File]::GetAccessControl($path).GetOwner([Security.Principal.SecurityIdentifier]) -ne $sid){
        throw '私钥所有者与当前用户不一致。'
    }
    $acl.SetAccessRuleProtection($true,$false)
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl','Allow')))
    [IO.File]::SetAccessControl($path,$acl)
}
function Test-LinkConfig($item) {
    $address=[string]$item.server
    if($address.Length -gt 253 -or $address -cnotmatch '^[a-zA-Z0-9][a-zA-Z0-9.-]*$' -or
        [int]$item.port -lt 1 -or [int]$item.port -gt 65535 -or
        $item.model -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,119}$' -or $item.model -match 'cloud'){
        throw '请检查服务器地址、端口和本地模型名称。'
    }
}
function Invoke-LinkLocal($endpoint,$data) {
    if($endpoint -notin @('/api/show','/api/chat','/api/tags')) {throw '无效的接口。'}
    $http=[Net.HttpWebRequest]::Create("http://127.0.0.1:11434$endpoint")
    $http.Proxy=$null
    $http.AllowAutoRedirect=$false
    $http.Timeout=155000
    $http.ReadWriteTimeout=155000
    if ($null -ne $data) {
        $http.Method='POST'
        $http.ContentType='application/json'
        $bytes=$utf8.GetBytes((ConvertTo-Json -InputObject $data -Depth 24 -Compress))
        $http.ContentLength=$bytes.Length
        $s=$http.GetRequestStream()
        try { $s.Write($bytes,0,$bytes.Length) } finally { $s.Dispose() }
    }
    $response=$http.GetResponse()
    try {
        if ([int]$response.StatusCode -ne 200) {throw '本机 Ollama 不可用。'}
        $reader=New-Object IO.StreamReader($response.GetResponseStream(),$utf8)
        try {return ($reader.ReadToEnd()|ConvertFrom-Json)} finally {$reader.Dispose()}
    } finally {$response.Dispose()}
}
function Invoke-LinkRequest($request,$model) {
    if ($request.path -cnotin @('/api/show','/api/chat') -or $request.body.model -isnot [string] -or $request.body.model -cne $model) {
        throw '仅允许选定模型。'
    }
    $info=Invoke-LinkLocal '/api/show' @{model=$model}
    if($info.remote_host -or $info.remote_model -or !$info.capabilities){throw '请使用本地模型。'}
    if($request.path -ceq '/api/show'){ return @{capabilities=@($info.capabilities)} }
    $body=$request.body
    if ($body.messages.Count -ne 2 -or $body.messages[0].role -cne 'system' -or
        $body.messages[1].role -cne 'user' -or $body.tools -or $body.stream -ne $false -or
        $body.format.type -ne 'object' -or $body.messages[1].images.Count -gt 1) { throw '请求格式无效。' }
    $user=@{role='user';content=[string]$body.messages[1].content}
    if($body.messages[1].images){$user.images=@([string]$body.messages[1].images[0])}
    $safe=@{model=$model;stream=$false;think=$false;keep_alive='15m';format=$body.format
        messages=@(@{role='system';content=[string]$body.messages[0].content},$user)
        options=@{num_predict=512;temperature=0}}
    $answer=Invoke-LinkLocal '/api/chat' $safe
    if($answer.message.tool_calls){throw '不接受工具调用。'}
    return @{done=$answer.done;done_reason=$answer.done_reason;message=@{content=$answer.message.content}
        eval_count=$answer.eval_count;prompt_eval_count=$answer.prompt_eval_count
        load_duration=$answer.load_duration;prompt_eval_duration=$answer.prompt_eval_duration;eval_duration=$answer.eval_duration}
}
function Write-LinkState($message) {
    [IO.File]::WriteAllText($statusFile,"$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $message",$utf8)
}
function Start-LinkChannel($item) {
    Test-LinkConfig $item
    $address=$item.server
    $port=[int]$item.port
    $proc=New-Object Diagnostics.Process
    $start=$proc.StartInfo
    $start.FileName=$ssh
    $start.WorkingDirectory=$folder
    $start.UseShellExecute=$false
    $start.CreateNoWindow=$true
    $start.RedirectStandardInput=$true
    $start.RedirectStandardOutput=$true
    $start.RedirectStandardError=$true
    $start.StandardOutputEncoding=$utf8
    $start.Arguments=(Get-LinkArguments)+' -p '+$port+' gg-ollama@'+$address+' groupguard'
    [void]$proc.Start()
    try {
        $errTask=$proc.StandardError.ReadToEndAsync()
        $writer=New-Object IO.StreamWriter($proc.StandardInput.BaseStream,$utf8)
        $writer.NewLine="`n"
        $writer.AutoFlush=$true
        $ready=$false
        while ($true) {
            $read=$proc.StandardOutput.ReadLineAsync()
            if(!$read.Wait(70000)){throw '心跳超时'}
            $line=$read.Result
            if($null -eq $line){break}
            if($line.Length -gt 1048576){throw '请求过大'}
            $request=$line|ConvertFrom-Json
            if($request.ready -eq 1){$ready=$true;Write-LinkState '隧道在线，等待模型请求';continue}
            if(!$ready){throw '未收到连接确认'}
            if($request.ping -eq 1){$writer.WriteLine('pong');Write-LinkState '隧道在线';continue}
            try{
                $reply=Invoke-LinkRequest $request $item.model
                $result=ConvertTo-Json -InputObject $reply -Compress -Depth 12
                Write-LinkState '隧道在线，本机模型可用'
            } catch {
                $result='{"error":"local_unavailable"}'
                Write-LinkState '通道在线，请检查 Ollama 是否启动及模型是否匹配'
            }
            $writer.WriteLine($result)
        }
        if($errTask.Wait(2000) -and $errTask.Result -match 'HOST IDENTIFICATION HAS CHANGED|Host key verification failed'){
            Write-LinkState '服务器身份校验失败，已停止。请独立核对服务器公钥。'
            return 'pin'
        }
        if($ready){return 'retry'}
        return 'offline'
    } finally {
        if(!$proc.HasExited){$proc.Kill()}
        $proc.Dispose()
    }
}
function Show-LinkStatus {
    if (Test-Path -LiteralPath $statusFile) {
        $last=[IO.File]::ReadAllText($statusFile,$utf8)
        if($last -match '在线|连接中' -and ([DateTime]::UtcNow-[IO.File]::GetLastWriteTimeUtc($statusFile)).TotalSeconds -gt 190){
            Write-Host '近期没有收到心跳，请检查连接。上次状态如下。'
        }
        Write-Host $last
    } else { Write-Host '尚未配对。' }
}
function Get-LinkFiles {
    if(!(Test-Path -LiteralPath $folder)){return}
    $dir=Get-Item -LiteralPath $folder -Force
    if(!$dir.PSIsContainer -or ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw '连接目录异常，已停止。'}
    $owned=@('GroupGuard-Link.ps1','link.json','known_hosts','id_ed25519','id_ed25519.pub','paused','worker.pid','status.txt')
    $files=@(Get-ChildItem -LiteralPath $folder -Force | Where-Object {$_.Name -in $owned})
    foreach($file in $files){
        if($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $file.LinkType){
            throw "发现非普通文件 $($file.Name)，请先核对，已停止。"
        }
    }
    if('GroupGuard-Link.ps1' -in $files.Name){
        $reader=[IO.File]::OpenText($installed)
        try{$header=$reader.ReadLine()}finally{$reader.Dispose()}
        if($header -notlike '# GroupGuard Link for Windows*'){
            throw '发现其他同名脚本，已停止。'
        }
    } elseif('id_ed25519' -in $files.Name -or 'id_ed25519.pub' -in $files.Name -or 'known_hosts' -in $files.Name){
        if('id_ed25519.pub' -notin $files.Name -or [IO.File]::ReadAllText("$key.pub").Trim() -cnotmatch '^ssh-ed25519 [A-Za-z0-9+/]{68} GroupGuard$'){
            throw '缺少专用脚本且无法核对密钥，已保留文件。'
        }
    }
    $files
}
function Test-LinkStartup {
    if(!(Test-Path -LiteralPath $startupKey)){return $false}
    $entry=(Get-ItemProperty -LiteralPath $startupKey).$runName
    if($null -eq $entry){return $false}
    if($entry -ne $startupCommand){throw '同名自启项不属于此工具，已停止，请先核对。'}
    return $true
}
function Get-LinkProcesses {
    # A leftover PID can now belong to another program. Match the actual launch commands instead.
    $pattern='^"?'+[regex]::Escape($ssh)+'"? '+[regex]::Escape((Get-LinkArguments))+' -p [0-9]{1,5} gg-ollama@[a-z0-9.-]+ groupguard$'
    foreach($proc in (Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='ssh.exe'")){
        if(!$proc.CommandLine -or $proc.ProcessId -eq $PID){continue}
        $command=$proc.CommandLine.TrimEnd()
        if(($proc.ExecutablePath -eq $ps -and ($command -eq $startupCommand -or $command -eq "$ps $workerArgs")) -or
           ($proc.ExecutablePath -eq $ssh -and $command -match $pattern)){
            $proc
        }
    }
}
function Disconnect-Link {
    foreach($proc in (Get-LinkProcesses | Sort-Object Name)){
        $process=Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue
        if(!$process){continue}
        try {
            # Bind the handle before checking the creation time, so a recycled PID is never killed.
            $null=$process.Handle
            if($process.HasExited){continue}
            if([Math]::Abs(($process.StartTime-$proc.CreationDate).TotalMilliseconds) -gt 1){throw '进程已变化，请重试。'}
            $process.Kill()
            if(!$process.WaitForExit(5000)){throw '连接进程仍在运行，请重试。'}
        } finally {$process.Dispose()}
    }
    if(Get-LinkProcesses){throw '连接进程仍在运行，请先关闭其他连接工具窗口后重试。'}
}
function Uninstall-Link {
    $files=@(Get-LinkFiles)
    $null=Test-LinkStartup
    $size=($files | Measure-Object -Property Length -Sum).Sum
    Write-Host ''
    Write-Host '彻底卸载本机 GroupGuard 连接工具' -ForegroundColor Yellow
    Write-Host "  目录  $folder"
    Write-Host "  文件  $($files.Count) 个，共 $([long]$size) 字节"
    foreach($file in $files){Write-Host "        $($file.Name)"}
    Write-Host '  断开本机专用隧道并取消登录自启。保留 Ollama、模型、系统 SSH 和下载的启动文件。'
    Write-Host '  专用密钥删除后无法恢复。再次使用需在两端重新配对。'
    if((Read-Host '输入 UNINSTALL 确认，直接回车取消') -cne 'UNINSTALL'){Write-Host '已取消，未做更改。';return}
    $null=Get-LinkFiles
    if(Test-LinkStartup){Remove-ItemProperty -LiteralPath $startupKey -Name $runName}
    Disconnect-Link
    # Never recurse; leave unrelated content alone, even inside the dedicated directory.
    # Remove the installed script last, so an interrupted cleanup can still verify ownership.
    foreach($file in @(Get-LinkFiles | Sort-Object @{Expression={$_.FullName -eq $installed}})){
        [IO.File]::Delete($file.FullName)
    }
    if((Test-LinkStartup) -or (Get-LinkProcesses) -or (Get-LinkFiles)){throw '仍有残留，请重新运行卸载。'}
    if(Test-Path -LiteralPath $folder){
        if(@(Get-ChildItem -LiteralPath $folder -Force).Count){Write-Warning '已保留目录中的其他文件。'}
        else{[IO.Directory]::Delete($folder,$false)}
    }
    Write-Host '本机卸载检查通过。服务器端请另行运行 gg ollama uninstall。' -ForegroundColor Green
}
function Stop-LinkWorker {
    [IO.File]::WriteAllText((Join-Path $folder 'paused'),'1',$utf8)
    Disconnect-Link
    Write-LinkState '已暂停'
}
function Start-LinkWorker {
    if(!(Test-Path -LiteralPath $config)){throw '请先配对。'}
    Stop-LinkWorker
    [IO.File]::WriteAllText((Join-Path $folder 'paused'),'0',$utf8)
    Write-LinkState '连接中'
    Start-Process -FilePath $ps -ArgumentList $workerArgs -WindowStyle Hidden
    Start-Sleep -Seconds 3
    Show-LinkStatus
    if([IO.File]::ReadAllText($statusFile,$utf8).EndsWith('连接中')){
        Write-Host '连接仍在启动。若长时间没有变化，请检查 SSH 端口、OpenSSH 客户端及 PowerShell 脚本执行策略。'
    }
}
function Register-Link {
    if(!(Test-Path -LiteralPath $ssh)){throw '请在 Windows 可选功能中安装 OpenSSH 客户端。'}
    $names=@((Invoke-LinkLocal '/api/tags' $null).models|ForEach-Object {$_.name}|Where-Object {$_ -notmatch 'cloud'})
    if(!$names.Count){throw '本机没有可用的 Ollama 模型。'}
    $serverAddress=(Read-Host '云服务器 IP 或域名').Trim()
    $serverPort=Read-Host 'SSH 端口（回车 22）'
    if(!$serverPort){$serverPort=22}
    $preferred='qwen3.5:9b-q8_0'
    if($preferred -notin $names){$preferred=$names[0]}
    for($i=0;$i -lt $names.Length;$i++){Write-Host "  $($i+1). $($names[$i])"}
    $index=Read-Host "选择模型编号（回车 $preferred）"
    if($index){
        if([int]$index -lt 1 -or [int]$index -gt $names.Length){throw '编号无效。'}
        $preferred=$names[([int]$index - 1)]
    }
    $item=@{server=$serverAddress;port=[int]$serverPort;model=$preferred}
    Test-LinkConfig $item
    $info=Invoke-LinkLocal '/api/show' @{model=$preferred}
    if($info.remote_host -or $info.remote_model -or !$info.capabilities){throw '请使用本地模型。'}
    if(!(Test-Path -LiteralPath $key)){
        $gen=Join-Path (Split-Path -Parent $ssh) 'ssh-keygen.exe'
        $argsGen='-q -t ed25519 -C GroupGuard -N "" -f "'+$key+'"'
        $generated=Start-Process -FilePath $gen -ArgumentList $argsGen -WindowStyle Hidden -Wait -PassThru
        if($generated.ExitCode -ne 0){throw '生成专用密钥失败。'}
    }
    if((Get-Item -LiteralPath $key).Attributes -band [IO.FileAttributes]::ReparsePoint){throw '专用密钥不能使用链接。'}
    Protect-LinkKey $key
    Write-Host '云服务器上运行 gg ollama pair，并粘贴下一行公钥。不要发送私钥。' -ForegroundColor Cyan
    Write-Host ([IO.File]::ReadAllText("$key.pub").Trim()) -ForegroundColor Green
    $serverKey=(Read-Host '请粘贴通过可信 SSH 终端获得的服务器公钥').Trim()
    if($serverKey -cnotmatch '^ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43}$'){throw '请粘贴完整的 ssh-ed25519 服务器公钥。'}
    $hostField=$serverAddress
    if([int]$serverPort -ne 22){$hostField="[$serverAddress]:$serverPort"}
    if(Test-Path -LiteralPath $config){Stop-LinkWorker}
    [IO.File]::WriteAllText($pins,"$hostField $serverKey`n",$utf8)
    [IO.File]::WriteAllText($config,($item|ConvertTo-Json),$utf8)
    $auto=Read-Host '是否在当前用户登录 Windows 后自动连接？[Y/n]'
    $null=Test-LinkStartup
    if($auto -notmatch '^(n|no)$'){
        New-ItemProperty -Path $startupKey -Name $runName -Value $startupCommand -PropertyType String -Force|Out-Null
    } else {
        Remove-ItemProperty -Path $startupKey -Name $runName -ErrorAction SilentlyContinue
    }
    Start-LinkWorker
    Write-Host "在线后，在云服务器运行 gg ollama ssh $preferred" -ForegroundColor Cyan
}
if($Mode -eq 'SelfTest'){
    Test-LinkConfig @{server='localhost';port=22;model='local'}
    Write-Host 'GroupGuard Link self-test OK'
    return
}
if($Mode -eq 'Uninstall'){Uninstall-Link;return}
if($Mode -eq 'Run'){
    if([IO.File]::ReadAllText((Join-Path $folder 'paused')) -ne '0'){return}
    $lock=New-Object Threading.Mutex($false,'Local\GroupGuardOllamaLink')
    try {
        if(!$lock.WaitOne(0)){return}
    } catch [Threading.AbandonedMutexException] {}
    try{
        [IO.File]::WriteAllText((Join-Path $folder 'worker.pid'),[string]$PID,$utf8)
        $item=[IO.File]::ReadAllText($config,$utf8)|ConvertFrom-Json
        $delay=2
        while([IO.File]::ReadAllText((Join-Path $folder 'paused')) -eq '0'){
            try{$state=Start-LinkChannel $item} catch {$state='offline'}
            if($state -eq 'pin'){break}
            if($state -eq 'retry'){$delay=2}
            Write-LinkState "连接中断或未获授权，$delay 秒后重连"
            Start-Sleep -Seconds $delay
            $delay=[Math]::Min(60,$delay*2)
        }
    } finally { $lock.ReleaseMutex();$lock.Dispose() }
    return
}
if($Mode -eq 'Status'){Show-LinkStatus;return}
$files=@(Get-LinkFiles)
if($Mode -eq 'Stop'){if($files.Count){Stop-LinkWorker};return}
if($Mode -eq 'Menu' -and ($files.Count -or (Test-LinkStartup))){
    Write-Host ''
    Write-Host 'GroupGuard  |  Ollama 连接工具' -ForegroundColor Cyan
    Show-LinkStatus
    Write-Host ''
    Write-Host '  1. 连接或重连'
    Write-Host '  2. 暂停连接'
    Write-Host '  3. 重新配对或更换模型'
    Write-Host '  4. 取消登录自启并断开'
    Write-Host '  5. 彻底卸载连接工具' -ForegroundColor Yellow
    Write-Host '  0. 退出'
    Write-Host ''
    switch(Read-Host '请选择序号'){
        '1' {if(!(Test-Path -LiteralPath $config)){Write-Host '请先选择 3 完成配对。';return}}
        '2' {if($files.Count){Stop-LinkWorker};return}
        '3' {$Mode='Setup'}
        '4' {
            if(Test-LinkStartup){Remove-ItemProperty -LiteralPath $startupKey -Name $runName}
            if($files.Count){Stop-LinkWorker}
            return
        }
        '5' {Uninstall-Link;return}
        default {return}
    }
}
if(!(Test-Path -LiteralPath $folder)){New-Item -Path $folder -ItemType Directory |Out-Null}
if($source -ne $installed){
    if(!$source){throw '请使用原版启动文件。'}
    $payload=[IO.File]::ReadAllText($source,$utf8)
    if($source.EndsWith('.cmd',[StringComparison]::OrdinalIgnoreCase)){$payload=$payload.Substring($payload.IndexOf('# GroupGuard Link for Windows'))}
    [IO.File]::WriteAllText($installed,$payload,(New-Object Text.UTF8Encoding($true)))
}
if($Mode -eq 'Setup' -or !(Test-Path -LiteralPath $config)){Register-Link;return}
Start-LinkWorker

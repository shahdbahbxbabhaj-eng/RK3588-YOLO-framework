<#
.SYNOPSIS
  PC-side probe for the RK3588 bring-up. Prints one JSON object to stdout.

.DESCRIPTION
  Read-only. Reports: adapters + IPv4, route to the board subnet, ARP neighbours,
  TCP/22 reachability, SSH alias resolution, and USB gadget enumeration.
  Never invokes ICMP (some sandboxes block it and produce false negatives).

.EXAMPLE
  pwsh connect/checks/probe_pc.ps1
  pwsh connect/checks/probe_pc.ps1 -Subnet 192.168.138 -BoardIp 192.168.138.10 -SshAlias lubancat
#>
[CmdletBinding()]
param(
  [string]$Subnet  = '192.168.138',
  [string]$BoardIp = '192.168.138.10',
  [string]$SshAlias = 'lubancat',
  [int]$Port = 22,
  [int]$TcpTimeoutMs = 1200
)

$ErrorActionPreference = 'SilentlyContinue'

function Test-TcpPort($ip, $port, $ms) {
  $c = New-Object System.Net.Sockets.TcpClient
  try {
    $ar = $c.BeginConnect($ip, $port, $null, $null)
    if ($ar.AsyncWaitHandle.WaitOne($ms)) { $c.EndConnect($ar); return $true }
    return $false
  } catch { return $false } finally { $c.Close() }
}

# --- adapters ---
$adapters = Get-NetAdapter | ForEach-Object {
  $cfg = Get-NetIPAddress -InterfaceIndex $_.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1
  [pscustomobject]@{
    name   = $_.Name
    desc   = $_.InterfaceDescription
    status = "$($_.Status)"
    speed  = "$($_.LinkSpeed)"
    mac    = "$($_.MacAddress)"
    ipv4   = if ($cfg) { $cfg.IPAddress } else { $null }
    prefix = if ($cfg) { $cfg.PrefixLength } else { $null }
  }
}

# --- route ---
$route = Get-NetRoute -AddressFamily IPv4 -ErrorAction SilentlyContinue |
  Where-Object { $_.DestinationPrefix -like "$Subnet.*" } |
  Select-Object DestinationPrefix, NextHop, InterfaceAlias

# --- ARP neighbours on the board subnet ---
$arp = @()
$arpOut = & arp.exe -a 2>$null
$arpOut | ForEach-Object {
  $line = "$_".Trim()
  if ($line -match "^\s*($([regex]::Escape($Subnet))\.\d+)\s+([0-9a-fA-F-]{17})\s+(\w+)") {
    $arp += [pscustomobject]@{ ip = $Matches[1]; mac = $Matches[2]; type = $Matches[3] }
  }
}

# --- L2 poke: UDP sweep to populate ARP (no listener needed) ---
$udp = New-Object System.Net.Sockets.UdpClient
try {
  $local = ($adapters | Where-Object { $_.ipv4 -like "$Subnet.*" } | Select-Object -First 1).ipv4
  if ($local) {
    $udp.Client.Bind((New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Parse($local), 0)))
    $payload = [byte[]](0)
    $localHost = [int]($local.Split('.')[3])
    1..254 | ForEach-Object {
      if ($_ -ne $localHost) {
        $null = $udp.Send($payload, 1, (New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Parse("$Subnet.$_"), 9)))
      }
    }
    Start-Sleep -Milliseconds 700
  }
} catch { } finally { $udp.Close() }

$arp = @()
(& arp.exe -a 2>$null) | ForEach-Object {
  if ("$_" -match "^\s*($([regex]::Escape($Subnet))\.\d+)\s+([0-9a-fA-F-]{17})\s+(\w+)") {
    $arp += [pscustomobject]@{ ip = $Matches[1]; mac = $Matches[2]; type = $Matches[3] }
  }
}

# --- TCP reachability ---
$tcp = [ordered]@{}
$tcp[$BoardIp] = Test-TcpPort $BoardIp $Port $TcpTimeoutMs

# --- USB gadget enumeration ---
$usb = Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
  $_.InstanceId -match 'VID_2207|VID_046D&PID_C077' -or $_.FriendlyName -match 'RNDIS'
} | ForEach-Object {
  [pscustomobject]@{
    class = "$($_.Class)"
    name  = "$($_.FriendlyName)"
    id    = "$($_.InstanceId)"
  }
}

# --- ssh alias in user config? ---
$sshCfg = Join-Path $env:USERPROFILE '.ssh\config'
$aliasFound = if (Test-Path $sshCfg) {
  (Get-Content $sshCfg) -match "^\s*Host\s+$([regex]::Escape($SshAlias))\b" | Select-Object -First 1 | ForEach-Object { $true }
} else { $false }

$result = [pscustomobject]@{
  subnet        = $Subnet
  board_ip      = $BoardIp
  ssh_alias     = $SshAlias
  adapters      = @($adapters)
  route         = @($route)
  arp_neighbors = @($arp)
  board_in_arp  = [bool](@($arp) | Where-Object { $_.ip -eq $BoardIp })
  tcp           = $tcp
  usb_gadget    = @($usb)
  ssh_alias_in_config = [bool]$aliasFound
  verdict = [pscustomobject]@{
    link_up   = [bool](@($adapters) | Where-Object { $_.status -eq 'Up' -and $_.speed -match 'Gbps' })
    l2_ok     = [bool](@($arp) | Where-Object { $_.ip -eq $BoardIp })
    l3_ok     = [bool]$tcp[$BoardIp]
    usb_ok    = [bool](@($usb).Count -gt 0)
  }
}

$result | ConvertTo-Json -Depth 6 -Compress:$false

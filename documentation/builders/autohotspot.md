# Auto-Hotspot

The Auto-Hotspot function enables the Jukebox to switch its connection between a known WiFi network and an automatically generated hotspot, allowing access via SSH or Web App.

> [!IMPORTANT]
> Please configure the WiFi connection to your home access point before enabling this feature!

## How it works (NetworkManager, Raspberry Pi OS Bookworm/Trixie)

``` mermaid
flowchart TD
    A[systemd timer: boot + 20 s, then every minute] --> B{WiFi connected?}
    B -- yes, known network --> Z[nothing to do]
    B -- hotspot is active --> C{clients connected to the hotspot?}
    C -- yes --> Z2[keep hotspot]
    C -- no --> D{known WiFi in range?}
    D -- yes --> E[hotspot down, connect to known WiFi]
    D -- no --> Z2
    E -- fails --> F[hotspot again]
    B -- no --> G[wait up to 45 s for NetworkManager]
    G -- connected --> Z
    G -- timeout --> H{known WiFi in range?}
    H -- yes --> E
    H -- no --> F[start hotspot]
```

* A known WiFi is always tried first. After boot (or a WiFi loss) the Jukebox waits up to
  45 seconds (`AP_GRACE_SECONDS`) for NetworkManager to connect on its own, then it starts the hotspot.
* While the hotspot is up, the check runs about once a minute. It switches back to a known WiFi
  as soon as one is in range, **but never while a device is connected to the hotspot**.
* The hotspot has a fixed IP (default `10.0.0.1`), so the Web App is at `http://10.0.0.1`.
  Clients also get `jukebox.local` and `<hostname>.local` resolved to this IP by the hotspot's DNS.
  If a phone does not resolve `.local` names (some Android versions), use the IP.
* The hotspot profile never connects by itself (`autoconnect=false`); only the script starts it.

## Enable it

There is **no default password**. The installer asks for the SSID and a password
(8 to 63 characters, typed hidden) when you answer `y` to the Autohotspot question.
For an unattended installation, set the password in the environment and never commit it:

``` bash
export AUTOHOTSPOT_PASSWORD='your-own-password'
```

Default settings (SSID gets the hostname appended):

``` text
* SSID              : Phoniebox_Hotspot_<hostname>
* Password          : (none, you choose it)
* WiFi Country Code : current country of the Pi, otherwise DE
* IP                : 10.0.0.1
```

> [!IMPORTANT]
> Please configure the WiFi connection to your home access point before enabling this feature.
> If the home network uses `10.0.0.x` addresses, choose another hotspot IP (e.g. `192.168.50.1`).

## Change SSID, password or IP

The settings (including the password) are stored in a file only root can read:
`/etc/phoniebox-autohotspot.conf`. Nothing secret is stored in the script or in this repository.

``` bash
sudo nano /etc/phoniebox-autohotspot.conf   # AP_SSID, AP_PASSWORD, AP_IP, AP_GRACE_SECONDS
sudo autohotspot -r                         # re-create the hotspot profile
```

The new values are used the next time the hotspot starts. To see them right away: `sudo autohotspot -a`.

## Disabling automatism

Auto-Hotspot can be enabled or disabled using the Web App or RPC Commands.

Disabling the Auto-Hotspot stops the timer and maintains the last connection state until reboot.

``` bash
sudo autohotspot -a        # hotspot on now, periodic checks stopped
sudo autohotspot -t        # checks on again, back to the normal WiFi when it is in range
sudo systemctl disable --now autohotspot.timer   # permanently off (re-run the installer to remove everything)
```

> [!IMPORTANT]
> If you disable this feature, you will lose access to the Jukebox if you are not near a known WiFi after reboot!

## Troubleshooting

### AutoHotspot functionality is not working

Check the `autohotspot.service` status

``` bash
sudo systemctl status autohotspot.service
```

and logs

``` bash
sudo journalctl -u autohotspot.service -n 50
```

### Jukebox is not connecting to the known WiFi

The script will fall back to the hotspot, ensuring you still have some type of connection.

Check your WiFi configuration.

### You need to add a new WiFi network to the Raspberry Pi

#### Using the command line

Connect to the hotspot, open a terminal (SSH to the hotspot IP) and add the network with NetworkManager:

``` bash
sudo nmcli device wifi connect "<SSID>" password "<password>" ifname wlan0
```

(or use [raspi-config](https://www.raspberrypi.com/documentation/computers/configuration.html#wireless-lan)).
A new network is picked up on the next check. Run `sudo autohotspot` to switch immediately.

### The hotspot does not appear

* `sudo journalctl -u autohotspot.service -n 50` shows what the script decided.
* `nmcli connection show Phoniebox_Hotspot | grep -E "ipv4.method|wireless.mode"` must show `shared` and `ap`.
* The WiFi country must be set (`iw reg get` must not say `country 00`), otherwise the radio may stay limited.
* If the Pi also has Ethernet, the hotspot still starts when no known WiFi is found; the clients then get internet through the cable.

### Back to normal WiFi only

``` bash
sudo systemctl disable --now autohotspot.timer
sudo nmcli connection down Phoniebox_Hotspot
sudo nmcli connection up "<your home profile>"
```

## Notes for the older dhcpcd setup

Systems with `dhcpcd` (Buster/Bullseye) use `hostapd` + `dnsmasq` instead of NetworkManager. This
variant is still in the installer but is not tested on Trixie. The password rule above applies as well.

## Resources

* [Raspberry Connect - Auto WiFi Hotspot Switch](https://www.raspberryconnect.com/projects/65-raspberrypi-hotspot-accesspoints/158-raspberry-pi-auto-wifi-hotspot-switch-direct-connection)
* [Raspberry Pi - Configuring networking](https://www.raspberrypi.com/documentation/computers/configuration.html#using-the-command-line)
* dhcpcd / wpa_supplicant
  * [hostapd](http://w1.fi/hostapd/)
  * [dnsmasq](https://thekelleys.org.uk/dnsmasq/doc.html)

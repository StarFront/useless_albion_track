# Botmeh

Bot de Discord en Python para seguir a siete jugadores de Albion Américas. El killbot publica kills y muertes con la fama PvP, el equipo de ambos personajes y el fondo `killbotfoto.jpg`. Los reportes de batallas muestran kills, muertes, asistencias, fama, daño y curación de los jugadores seguidos que figuran en el reporte.

## Comandos

| Comando | Función |
| --- | --- |
| `/configurar canales` | Elige los canales de avisos. Requiere Gestionar servidor. |
| `/killbot jugadores` | Muestra la lista de jugadores y sus IDs. |
| `/killbot ultimo jugador` | Muestra en privado el último kill o muerte disponible del jugador elegido. |
| `/batallas recientes [jugador]` | Lista hasta diez reportes recientes, con filtro opcional por jugador. |
| `/batallas participacion [dias]` | Resume batallas, kills, muertes y asistencias por jugador en un periodo de 1 a 30 días. |
| `/batallas detalle id` | Consulta una batalla por ID, incluso si quedó por debajo del umbral de avisos. |

Los avisos automáticos empiezan desde el momento en que se configuran los canales. El bot carga hasta 30 días de reportes de batallas al arrancar para que puedas consultar el historial. `data/botmeh.sqlite3` conserva los canales, los reportes y los avisos entregados al reiniciar. Conserva esa carpeta al actualizar el bot y ejecuta una sola instancia por base de datos.

## Despliegue en VexyHost

1. Crea una aplicación para Botmeh en Discord Developer Portal. En **Installation → Guild Install**, incluye los scopes `bot` y `applications.commands`. Invítala a tu servidor con los permisos **Ver canales**, **Enviar mensajes**, **Insertar enlaces** y **Adjuntar archivos**. [Guía de Discord](https://docs.discord.com/developers/quick-start/getting-started)
2. Usa una instancia de VexyHost con Python. En una instancia nueva, elige **Python Generic** en **Discord Bot Installer**. En **Startup**, selecciona **Python 3.10 o posterior** y pon `bot.py` como archivo de inicio. [Guía de VexyHost](https://help.vexyhost.com/es/discord-hosting/install-python)
3. Sube `bot.py`, `albion.py`, `config.py`, `embeds.py`, `killcard.py`, `storage.py`, `tracking.py`, `players.json`, `requirements.txt`, `killbotfoto.jpg` y la carpeta `cogs/` a la raíz de los archivos de la instancia.
4. Guarda `DISCORD_TOKEN` en el entorno del host o crea un `.env` a partir de `.env.example` en esa misma raíz. Usa el token de la aplicación Botmeh. Puedes fijar `DISCORD_GUILD_ID` al ID de tu servidor para registrar allí los comandos. Con el campo vacío, el registro es global.
5. Inicia el bot y ejecuta `/configurar canales` en Discord. Usa `/killbot ultimo jugador:Hnaz26` para comprobar la tarjeta y `/batallas recientes` para consultar los reportes que ya se hayan cargado.

## Configuración

| Variable | Valor inicial | Función |
| --- | --- | --- |
| `DISCORD_TOKEN` | Requerido | Token de la aplicación de Discord. |
| `DISCORD_GUILD_ID` | Vacío | Servidor donde se registran los comandos, si quieres acotarlos. |
| `BATTLE_MIN_PLAYERS` | `20` | Participantes totales del reporte para contarlo como batalla grande. |
| `KILL_POLL_SECONDS` | `60` | Intervalo de consulta del killbot. |
| `BATTLE_POLL_SECONDS` | `120` | Intervalo de consulta de batallas. |

`players.json` contiene los nombres con la capitalización de Albion y sus IDs verificados. Reinicia el bot para aplicar cambios de configuración. Para los avisos de batallas basta con que el ID figure en el reporte, incluso con cero kills y cero muertes.

## Fuentes de Albion

- **Gameinfo** resuelve los IDs y devuelve las kills y muertes recientes de cada jugador con los objetos equipados. En las pruebas devolvió hasta 10 eventos por tipo. Los iconos se descargan del servicio de renderizado del juego. [Killboard de Albion](https://albiononline.com/news/new-feature-killboard-1108) · [Servicio de iconos](https://forum.albiononline.com/index.php/Thread/131017-Update-on-API-New-Endpoints/)
- **Albion Battles** expone el historial paginado por ID de personaje y el detalle indexado de cada batalla. Se usa para las consultas de participación y los avisos de reportes completos. [Archivo de Américas](https://albionbattles.com/west)
- **AlbionBB** permite recuperar combates cuando Gameinfo falla o su historial corto queda por detrás del último sondeo. El índice de respaldo usa el nombre del personaje para localizar eventos y el bot confirma su ID en el detalle antes de incorporarlos. [AlbionBB West](https://albionbb.com/)

La cobertura y el tiempo de aparición de un evento dependen de la publicación e indexación de estas fuentes. El respaldo de kills y muertes busca hasta dos días atrás. Las batallas históricas se limitan a los últimos 30 días.

## Ejecutar en local

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
# Completa DISCORD_TOKEN en el archivo .env.
.\.venv\Scripts\python.exe bot.py
```

Pruebas locales sin credenciales de Discord.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

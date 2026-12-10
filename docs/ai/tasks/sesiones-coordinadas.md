---
task: sesiones-coordinadas
owner: none
status: HANDOFF
branch: feat/sesiones-coordinadas
updated: 2026-12-09T19:13:30-05:00
---

# Sesiones que se coordinan: un puerto, una verificación, poca memoria

Origen: Liramaru en WSL (14 GB, luego 18 GB) se colgaba con 3 webs de desarrollo, 2 API,
SQL Server legacy y `pytest -n 8` a la vez (2026-12-09).

## Specs (palabras del dueño, 2026-12-09)
- S1 «¿no crees que debería esto ir en Agent Core y Agent Core que lo implemente en cada [proyecto]?»
- S2 «Antes de terminar, apaga los servidores de desarrollo, las API y los contenedores que levantaste. No corras la verificación completa con más de una web de desarrollo encendida. Usa pytest -n 4.»
- S3 «lo que yo te digo es que se haga una una sola [verificación] … optimizar la memoria y optimizar el proceso de trabajo lo máximo posible.»
- S4 «lo que yo quiero es que las sesiones entre sesiones se hablen y se integren entre ellas. No integrar de mandárselo a la integradora, sino que entre ellas se coordinen y usen un solo puerto si es que lo ven necesario.»
- S5 «Tanto login como Lira pueden ir juntos. En un mismo puerto, tal vez lo de la interfaz no, porque es un cambio muy grande … y eso tal vez iría en otro puerto, pero todos tal vez corriendo en una misma base de pruebas»
- S6 «cuando yo termino uno … en vez de mandárselo a la entregadora espera a que a que el compañero que tenía también termine … Entonces recién ahí se manda todo al development»
- S7 «si yo hago cinco features, puede llegar a hacer solo dos verificaciones»
- S8 «las dos sesiones tienen su propio historial de conversación … si algo no me gusta … de Login … le voy a hablar a la sesión de Login»
- S9 «si dos sesiones … se sobrepone hacia la otra, se pueden comunicar también y decir, oye … cuando tú termines, yo sigo … saber cuáles va a priorizar»
- S10 (compromiso del dueño) features más chicas y sesiones más cortas.

## Tasks
- [x] T1 (S2) Memoria: `resources.ram_gb` y costo por servidor; `tests.workers` (por defecto 4) en verify.quick/full; cada sesión registra lo que levantó y lo apaga al cerrar (hook de fin y `arp sessions set integrated|idle`); verify.full no arranca con más de una web de desarrollo encendida (avisa cuáles apagar).
- [x] T2 (S4 S5 S8) Grupo de vista previa: `arp preview join|leave|refresh`. Rama `preview/<grupo>` = merge de las ramas miembro en su propio worktree, una web + una API, una base QA por grupo. Prueba de merge al unirse: si choca o hay dos migraciones, la rama va a otro grupo. Cada sesión sigue en su worktree y su conversación; al commitear, refresca el grupo.
- [x] T3 (S3 S6 S7) Integrar en grupo: «lista» espera a los compañeros del grupo; cuando el último queda lista, esa sesión integra el grupo entero en una sola verificación completa. `--now` del dueño la saca del grupo. Sin integradora.
- [x] T4 (S9) Aviso de solape: al empezar, cada sesión declara qué toca (de `git diff` y del plan); si pisa a otra, se avisan por mensaje y el tablero muestra quién sigue a quién.
- [x] T5 Liramaru: `arp update`; quitar la integradora y los puertos por sesión de la skill liramaru-integrar y de AGENTS.md.

## Decisions
- Las bases `liramaru_test_<carpeta>` de pytest se quedan por worktree: cuestan disco, no RAM (Postgres comparte memoria entre bases) y evitan que el drop_all de una borre las tablas de otra. La base que se comparte es la de vista previa (QA), por grupo (S5).
- El gasto real es Node: cada web de desarrollo 1–2,5 GB. Por eso el ahorro está en los puertos, no en las bases.

## Log
- 2026-12-09 Abierta. Plan para el visto bueno del dueño.
- 2026-12-09 T1–T4 hechos. Decisiones de diseño: el grupo por defecto se llama `main`; la vista previa se rehace desde la punta de integración (reset + merges), así que nadie la edita; «ready» ahora significa «aprobado, esperando al grupo»; al integrar un grupo se apaga su vista previa antes de la verificación (si no, su web bloquearía la regla de una sola web).
- 2026-12-09 T5 hecho: Liramaru con `-n {workers}`, `[preview]` (scripts/vista-previa.sh, base liramaru_qa_grupo_<grupo>) y reglas en AGENTS.md y liramaru-integrar; plugin 2.1.0. Hallazgos: (1) `worktrees new` sacaba ramas de la fusión sin verificar durante una integración — arreglado (b1ef74a); (2) el reloj de WSL salta ~2 s hacia atrás y daba 401 al azar en Liramaru — margen de 10 s en los tokens; la causa de fondo es systemd-timesyncd peleando con Hyper-V (el dueño lo desactiva).

import os
import json
import socket
import io
import pandas as pd
import pyodbc
from functools import wraps
from flask import Flask, render_template, request, jsonify, redirect, url_for, send_file
from dotenv import load_dotenv
from datetime import datetime

# 1. CARGA DE ENTORNO
load_dotenv()

app = Flask(__name__)
app.secret_key = 'secreto_biblioteca_undac' # Cambia esto por algo seguro en producción

CONFIG_FILE = 'config.json'

# ==========================================
# HELPERS (BASES DE DATOS Y CONFIG)
# ==========================================

def get_db_connection():
    try:
        conn_str = (
            f"DRIVER={os.getenv('DB_DRIVER')};"
            f"SERVER={os.getenv('DB_SERVER')};"
            f"DATABASE={os.getenv('DB_DATABASE')};"
            f"Trusted_Connection={os.getenv('DB_TRUSTED_CONNECTION')};"
        )
        return pyodbc.connect(conn_str, timeout=3)
    except Exception as e:
        print(f"--- ERROR BD --- : {e}")
        return None

def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                return json.load(f)
        except:
            return None
    return None

def save_config_json(data):
    with open(CONFIG_FILE, 'w') as f:
        json.dump(data, f)

# ==========================================
# DECORADORES DE SEGURIDAD (ROLES)
# ==========================================

def require_role(role_needed):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            cfg = load_config()
            
            # 1. Si no hay configuración, forzar Setup
            if not cfg: 
                return redirect(url_for('setup'))
            
            # 2. Protección de rutas
            if role_needed == 'admin' and cfg.get('modo') != 'servidor':
                return "<h1>⛔ Acceso Denegado</h1><p>Esta máquina es una Terminal de Ingreso. No tiene permisos de administrador.</p>", 403
            
            if role_needed == 'terminal' and cfg.get('modo') != 'terminal':
                return redirect(url_for('admin_dashboard'))
                
            return f(*args, **kwargs)
        return decorated_function
    return decorator

# ==========================================
# RUTAS DE NAVEGACIÓN PRINCIPAL
# ==========================================

@app.route('/')
def index():
    cfg = load_config()
    
    # Si no está configurado, ir a Setup
    if not cfg:
        return redirect(url_for('setup'))
    
    # Redirección según rol
    if cfg.get('modo') == 'servidor':
        return redirect(url_for('admin_dashboard'))
    elif cfg.get('modo') == 'terminal':
        return render_template('ingreso.html', piso=cfg.get('piso'))
    else:
        return redirect(url_for('setup'))

@app.route('/setup')
def setup():
    # Si ya existe config, bloquear setup (salvo borrado manual)
    if load_config():
        return redirect(url_for('index'))
    return render_template('setup.html')

# ==========================================
# API: PROCESAR INGRESO (SOLO TERMINALES)
# ==========================================

@app.route('/procesar_ingreso', methods=['POST'])
@require_role('terminal')
def procesar_ingreso():
    cfg = load_config()
    piso = cfg['piso'] # El piso se saca del archivo local, no del usuario
    
    data = request.json
    codigo = data.get('codigo')
    
    if not codigo: return jsonify({'status': 'error', 'msg': 'Código vacío'})
    
    conn = get_db_connection()
    if not conn: return jsonify({'status': 'error', 'msg': 'Error de Conexión BD'})
    
    try:
        cursor = conn.cursor()
        sql = """
        DECLARE @out_msg nvarchar(100);
        DECLARE @out_nombre nvarchar(250);
        DECLARE @out_escuela nvarchar(100);
        DECLARE @out_semestre varchar(10);
        EXEC sp_RegistrarIngreso ?, ?, @out_msg OUTPUT, @out_nombre OUTPUT, @out_escuela OUTPUT, @out_semestre OUTPUT;
        SELECT @out_msg, @out_nombre, @out_escuela, @out_semestre;
        """
        cursor.execute(sql, (codigo, piso))
        row = cursor.fetchone()
        conn.commit()
        conn.close()

        if row and row[0] == 'ACCESO CONCEDIDO':
            return jsonify({
                'status': 'success', 
                'msg': row[0], 
                'alumno': row[1], 
                'escuela': row[2], 
                'semestre': row[3]
            })
        else:
            return jsonify({'status': 'error', 'msg': row[0] if row else 'Error desconocido'})
    except Exception as e:
        return jsonify({'status': 'error', 'msg': str(e)})

# ==========================================
# ZONA ADMIN (PANEL + GRÁFICOS + REPORTES)
# ==========================================

@app.route('/admin')
@require_role('admin')
def admin_dashboard():
    conn = get_db_connection()
    if not conn: return "Error de conexión a Base de Datos"
    
    cursor = conn.cursor()

    # 1. Total Hoy
    cursor.execute("SELECT COUNT(*) FROM RegistroIngresos WHERE CAST(FechaHora AS DATE) = CAST(GETDATE() AS DATE)")
    total_hoy = cursor.fetchone()[0]

    # 2. Por Piso (Diccionario para que jinja lo lea como pisos.get(1))
    cursor.execute("""
        SELECT Piso, COUNT(*) FROM RegistroIngresos 
        WHERE CAST(FechaHora AS DATE) = CAST(GETDATE() AS DATE) GROUP BY Piso
    """)
    pisos_dict = {row[0]: row[1] for row in cursor.fetchall()}

    # 3. Gráfico Horas
    cursor.execute("""
        SELECT DATEPART(HOUR, FechaHora) as Hora, COUNT(*) as Cantidad
        FROM RegistroIngresos
        WHERE CAST(FechaHora AS DATE) = CAST(GETDATE() AS DATE)
        GROUP BY DATEPART(HOUR, FechaHora) ORDER BY Hora
    """)
    datos_horas = cursor.fetchall()
    chart_horas_labels = [f"{row[0]}:00" for row in datos_horas]
    chart_horas_values = [row[1] for row in datos_horas]

    # 4. Gráfico Escuelas
    cursor.execute("""
        SELECT TOP 5 A.Escuela, COUNT(*) as Cantidad
        FROM RegistroIngresos R JOIN Alumnos A ON R.AlumnoID = A.AlumnoID
        WHERE CAST(R.FechaHora AS DATE) = CAST(GETDATE() AS DATE)
        GROUP BY A.Escuela ORDER BY Cantidad DESC
    """)
    datos_escuelas = cursor.fetchall()
    chart_escuelas_labels = [row[0] for row in datos_escuelas]
    chart_escuelas_values = [row[1] for row in datos_escuelas]

    # 5. Tabla Últimos Ingresos
    cursor.execute("""
        SELECT TOP 10 A.NombreCompleto, R.Piso, FORMAT(R.FechaHora, 'HH:mm:ss'), A.Escuela
        FROM RegistroIngresos R JOIN Alumnos A ON R.AlumnoID = A.AlumnoID
        ORDER BY R.FechaHora DESC
    """)
    ultimos = cursor.fetchall()
    
    conn.close()

    return render_template('admin.html', 
                           total_hoy=total_hoy, 
                           pisos=pisos_dict, 
                           ultimos=ultimos,
                           labels_horas=chart_horas_labels, 
                           data_horas=chart_horas_values,
                           labels_escuelas=chart_escuelas_labels, 
                           data_escuelas=chart_escuelas_values)

# --- FUNCIONALIDADES ADMIN (EXCEL Y REPORTES) ---

@app.route('/admin/subir_excel', methods=['POST'])
@require_role('admin')
def subir_excel():
    if 'archivo_excel' not in request.files: return jsonify({'status': 'error', 'msg': 'Falta archivo'})
    file = request.files['archivo_excel']
    if file.filename == '': return jsonify({'status': 'error', 'msg': 'Nombre vacío'})

    try:
        df = pd.read_excel(file, dtype={'DNI': str, 'CODIGO DE MATRICULA': str, 'SEMESTRE': str})
        df = df.fillna('')
        conn = get_db_connection()
        cursor = conn.cursor()
        insertados = 0
        
        for _, row in df.iterrows():
            dni = str(row.get('DNI', '')).strip()
            if not dni: continue
            
            # Insertar si no existe (Lógica simplificada)
            cursor.execute("IF NOT EXISTS (SELECT 1 FROM Alumnos WHERE DNI = ?) INSERT INTO Alumnos (NombreCompleto, DNI, CodigoMatricula, CorreoInstitucional, CorreoPersonal, Escuela, Facultad, Semestre) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", 
                           (dni, row.get('APELLIDOS Y NOMBRE'), dni, row.get('CODIGO DE MATRICULA'), row.get('CORREO INSTITUCIONAL'), row.get('CORREO PERSONAL'), row.get('ESCUELA'), row.get('FACULTAD'), row.get('SEMESTRE')))
            if cursor.rowcount > 0: insertados += 1
            
        conn.commit()
        conn.close()
        return jsonify({'status': 'success', 'msg': f'Se registraron {insertados} alumnos nuevos.'})
    except Exception as e:
        return jsonify({'status': 'error', 'msg': str(e)})

@app.route('/admin/reporte_hoy')
@require_role('admin')
def descargar_reporte():
    conn = get_db_connection()
    sql = """
    SELECT R.RegistroID, A.NombreCompleto, A.DNI, A.Escuela, R.Piso, FORMAT(R.FechaHora, 'HH:mm:ss') as Hora
    FROM RegistroIngresos R JOIN Alumnos A ON R.AlumnoID = A.AlumnoID
    WHERE CAST(R.FechaHora AS DATE) = CAST(GETDATE() AS DATE)
    ORDER BY R.FechaHora DESC
    """
    df = pd.read_sql(sql, conn)
    conn.close()

    output = io.BytesIO()
    writer = pd.ExcelWriter(output, engine='openpyxl') 
    df.to_excel(writer, index=False, sheet_name='Hoy')
    writer.close()
    output.seek(0)

    return send_file(output, download_name=f"Reporte_{datetime.now().strftime('%Y-%m-%d')}.xlsx", as_attachment=True)

@app.route('/admin/reporte_rango')
@require_role('admin')
def reporte_rango():
    inicio = request.args.get('inicio')
    fin = request.args.get('fin')
    
    if not inicio or not fin: return "Faltan fechas", 400

    conn = get_db_connection()
    sql = """
    SELECT R.RegistroID, A.NombreCompleto, A.DNI, A.Escuela, R.Piso, R.FechaHora
    FROM RegistroIngresos R JOIN Alumnos A ON R.AlumnoID = A.AlumnoID
    WHERE CAST(R.FechaHora AS DATE) >= ? AND CAST(R.FechaHora AS DATE) <= ?
    ORDER BY R.FechaHora DESC
    """
    df = pd.read_sql(sql, conn, params=(inicio, fin))
    conn.close()

    output = io.BytesIO()
    writer = pd.ExcelWriter(output, engine='openpyxl') 
    df.to_excel(writer, index=False, sheet_name='Rango')
    writer.close()
    output.seek(0)

    return send_file(output, download_name=f"Reporte_{inicio}_{fin}.xlsx", as_attachment=True)

# ==========================================
# API: CONFIGURACIÓN INICIAL (SETUP)
# ==========================================

@app.route('/api/check_db', methods=['GET'])
def check_db():
    conn = get_db_connection()
    if conn:
        conn.close()
        return jsonify({'status': 'ok'})
    return jsonify({'status': 'error'})

@app.route('/api/setup/registrar', methods=['POST'])
def registrar_equipo():
    data = request.json
    modo = data.get('modo')
    piso = data.get('piso', 0)
    hostname = socket.gethostname()

    conn = get_db_connection()
    if not conn: return jsonify({'status': 'error', 'msg': 'Sin conexión a BD'})
    cursor = conn.cursor()

    try:
        if modo == 'servidor':
            # Intentar reclamar servidor
            cursor.execute("UPDATE ConfiguracionSistema SET ServidorRegistrado = 1 WHERE ID = 1 AND ServidorRegistrado = 0")
            if cursor.rowcount == 0:
                conn.close()
                return jsonify({'status': 'error', 'msg': 'YA EXISTE un Servidor registrado. Use modo Terminal.'})
            
            conn.commit()
            save_config_json({'modo': 'servidor'})
            return jsonify({'status': 'success', 'redirect': '/admin'})

        elif modo == 'terminal':
            # Registrar terminal con piso único
            try:
                # Borrar registro previo de este host si existe
                cursor.execute("DELETE FROM Terminales WHERE NombrePC = ?", (hostname,))
                
                cursor.execute("INSERT INTO Terminales (Piso, NombrePC) VALUES (?, ?)", (piso, hostname))
                conn.commit()
                
                save_config_json({'modo': 'terminal', 'piso': piso})
                return jsonify({'status': 'success', 'redirect': '/'})
            except pyodbc.IntegrityError:
                return jsonify({'status': 'error', 'msg': f'El Piso {piso} ya está ocupado.'})

    except Exception as e:
        return jsonify({'status': 'error', 'msg': str(e)})
    finally:
        if conn: conn.close()

    return jsonify({'status': 'error', 'msg': 'Error desconocido'})

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
import os
import json
import socket
from functools import wraps
from flask import Flask, render_template, request, jsonify, redirect, url_for
import pyodbc
from dotenv import load_dotenv
from datetime import datetime

load_dotenv()

app = Flask(__name__)
app.secret_key = 'secreto_biblioteca_undac'

CONFIG_FILE = 'config.json'

# --- HELPERS BD ---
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
        print(f"Error BD: {e}")
        return None

# --- GESTIÓN DE CONFIGURACIÓN JSON ---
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

# --- DECORADORES DE SEGURIDAD ---
def require_role(role_needed):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            cfg = load_config()
            # 1. Si no hay config, mandar a configurar
            if not cfg: 
                return redirect(url_for('setup'))
            
            # 2. Si el rol no coincide (ej: pedir admin siendo terminal)
            if role_needed == 'admin' and cfg.get('modo') != 'servidor':
                return "<h1>Acceso Denegado: Esta máquina está configurada como Terminal de Ingreso.</h1>", 403
            
            if role_needed == 'terminal' and cfg.get('modo') != 'terminal':
                # Si un servidor intenta entrar a escanear, lo mandamos al admin
                return redirect(url_for('admin_dashboard'))
                
            return f(*args, **kwargs)
        return decorated_function
    return decorator

# ==========================================
# RUTAS DE NAVEGACIÓN
# ==========================================

@app.route('/')
def index():
    cfg = load_config()
    
    # CASO 1: Primera ejecución (sin config)
    if not cfg:
        return redirect(url_for('setup'))
    
    # CASO 2: Ya configurado
    if cfg.get('modo') == 'servidor':
        return redirect(url_for('admin_dashboard'))
    elif cfg.get('modo') == 'terminal':
        return render_template('ingreso.html', piso=cfg.get('piso'))
    else:
        return redirect(url_for('setup'))

@app.route('/setup')
def setup():
    # Si ya tiene config, no dejar entrar al setup salvo que se borre el archivo manual
    if load_config():
        return redirect(url_for('index'))
    return render_template('setup.html')

# --- ZONA TERMINAL ---
@app.route('/procesar_ingreso', methods=['POST'])
@require_role('terminal')
def procesar_ingreso():
    cfg = load_config()
    piso = cfg['piso']
    data = request.json
    codigo = data.get('codigo')
    
    if not codigo: return jsonify({'status': 'error', 'msg': 'Código vacío'})
    
    conn = get_db_connection()
    if not conn: return jsonify({'status': 'error', 'msg': 'Error BD'})
    
    try:
        cursor = conn.cursor()
        # Llamada a tu SP existente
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
            return jsonify({'status': 'success', 'msg': row[0], 'alumno': row[1], 'escuela': row[2], 'semestre': row[3]})
        else:
            return jsonify({'status': 'error', 'msg': row[0] if row else 'Error'})
    except Exception as e:
        return jsonify({'status': 'error', 'msg': str(e)})

# --- ZONA ADMIN ---
@app.route('/admin')
@require_role('admin')
def admin_dashboard():
    # AQUÍ VA TU LÓGICA DE ADMIN (Gráficos, conteos, etc.)
    # Por brevedad pongo un ejemplo simple, copia tus queries aquí
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM RegistroIngresos WHERE CAST(FechaHora AS DATE) = CAST(GETDATE() AS DATE)")
    total_hoy = cursor.fetchone()[0]
    conn.close()
    
    # Renderiza tu admin.html original, pasando las variables necesarias
    return render_template('admin.html', total_hoy=total_hoy) 
    # NOTA: Asegúrate que admin.html espere las variables que le pases aquí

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
    modo = data.get('modo') # 'servidor' o 'terminal'
    piso = data.get('piso', 0)
    hostname = socket.gethostname()

    conn = get_db_connection()
    if not conn: return jsonify({'status': 'error', 'msg': 'Sin conexión a BD'})
    cursor = conn.cursor()

    try:
        if modo == 'servidor':
            # INTENTAR RECLAMAR EL SERVIDOR
            # Hacemos un UPDATE condicional. Si ServidorRegistrado ya es 1, no afectará filas.
            cursor.execute("UPDATE ConfiguracionSistema SET ServidorRegistrado = 1 WHERE ID = 1 AND ServidorRegistrado = 0")
            if cursor.rowcount == 0:
                # Significa que ya estaba en 1
                conn.close()
                return jsonify({'status': 'error', 'msg': 'YA EXISTE un Servidor registrado en la red. Configure este equipo como Terminal.'})
            
            conn.commit()
            save_config_json({'modo': 'servidor'})
            return jsonify({'status': 'success', 'redirect': '/admin'})

        elif modo == 'terminal':
            # REGISTRAR PISO
            # La restricción UNIQUE en SQL saltará si el piso ya está usado
            try:
                # Limpiar registro previo de este hostname si existe (opcional)
                cursor.execute("DELETE FROM Terminales WHERE NombrePC = ?", (hostname,))
                
                cursor.execute("INSERT INTO Terminales (Piso, NombrePC) VALUES (?, ?)", (piso, hostname))
                conn.commit()
                
                save_config_json({'modo': 'terminal', 'piso': piso})
                return jsonify({'status': 'success', 'redirect': '/'})
            except pyodbc.IntegrityError:
                return jsonify({'status': 'error', 'msg': f'El Piso {piso} ya está ocupado por otra terminal.'})

    except Exception as e:
        return jsonify({'status': 'error', 'msg': str(e)})
    finally:
        if conn: conn.close()

    return jsonify({'status': 'error', 'msg': 'Error desconocido'})

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
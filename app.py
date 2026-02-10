import os
import io
from flask import Flask, render_template, request, jsonify
import pyodbc
import pandas as pd
from dotenv import load_dotenv
from datetime import datetime

# 1. CARGAR CONFIGURACIÓN SEGURA
load_dotenv()

app = Flask(__name__)

# 2. FUNCIÓN DE CONEXIÓN A SQL SERVER
def get_db_connection():
    try:
        conn_str = (
            f"DRIVER={os.getenv('DB_DRIVER')};"
            f"SERVER={os.getenv('DB_SERVER')};"
            f"DATABASE={os.getenv('DB_DATABASE')};"
            f"Trusted_Connection={os.getenv('DB_TRUSTED_CONNECTION')};"
        )
        return pyodbc.connect(conn_str)
    except Exception as e:
        print(f"--- ERROR DE CONEXIÓN BD --- : {e}")
        return None

# ==========================================
# RUTAS DE LOS PISOS (INGRESO)
# ==========================================

@app.route('/')
def index():
    return """
    <div style="text-align: center; font-family: sans-serif; padding-top: 50px;">
        <h1>Servidor Biblioteca UNDAC Activo</h1>
        <p>Accesos:</p>
        <a href="/piso1">Piso 1</a> | <a href="/piso2">Piso 2</a> | <a href="/piso3">Piso 3</a>
        <br><br>
        <a href="/admin"><b>PANEL ADMINISTRADOR</b></a>
    </div>
    """

@app.route('/piso1')
def piso1(): return render_template('ingreso.html', piso=1)

@app.route('/piso2')
def piso2(): return render_template('ingreso.html', piso=2)

@app.route('/piso3')
def piso3(): return render_template('ingreso.html', piso=3)

# API: PROCESAR EL ESCANEO (INGRESO)
@app.route('/procesar_ingreso', methods=['POST'])
def procesar_ingreso():
    data = request.json
    codigo = data.get('codigo')
    piso = data.get('piso')

    if not codigo: return jsonify({'status': 'error', 'msg': 'Código vacío'})

    conn = get_db_connection()
    if not conn: return jsonify({'status': 'error', 'msg': 'Error BD'})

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
                'status': 'success', 'msg': row[0], 'alumno': row[1], 'escuela': row[2], 'semestre': row[3]
            })
        else:
            return jsonify({'status': 'error', 'msg': row[0] if row else 'Error'})

    except Exception as e:
        return jsonify({'status': 'error', 'msg': str(e)})


# ==========================================
# ZONA ADMINISTRADOR (CON GRÁFICOS)
# ==========================================

@app.route('/admin')
def admin_dashboard():
    conn = get_db_connection()
    cursor = conn.cursor()

    # 1. Total Hoy
    cursor.execute("SELECT COUNT(*) FROM RegistroIngresos WHERE CAST(FechaHora AS DATE) = CAST(GETDATE() AS DATE)")
    total_hoy = cursor.fetchone()[0]

    # 2. Por Piso (Diccionario)
    cursor.execute("""
        SELECT Piso, COUNT(*) FROM RegistroIngresos 
        WHERE CAST(FechaHora AS DATE) = CAST(GETDATE() AS DATE) GROUP BY Piso
    """)
    pisos_dict = {row[0]: row[1] for row in cursor.fetchall()}

    # 3. GRÁFICO 1: Por Horas
    cursor.execute("""
        SELECT DATEPART(HOUR, FechaHora) as Hora, COUNT(*) as Cantidad
        FROM RegistroIngresos
        WHERE CAST(FechaHora AS DATE) = CAST(GETDATE() AS DATE)
        GROUP BY DATEPART(HOUR, FechaHora) ORDER BY Hora
    """)
    datos_horas = cursor.fetchall()
    chart_horas_labels = [f"{row[0]}:00" for row in datos_horas]
    chart_horas_values = [row[1] for row in datos_horas]

    # 4. GRÁFICO 2: Top Escuelas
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
                           total_hoy=total_hoy, pisos=pisos_dict, ultimos=ultimos,
                           labels_horas=chart_horas_labels, data_horas=chart_horas_values,
                           labels_escuelas=chart_escuelas_labels, data_escuelas=chart_escuelas_values)

# SUBIDA DE EXCEL
@app.route('/admin/subir_excel', methods=['POST'])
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
            dni = row.get('DNI', '')
            if not dni or len(str(dni).strip()) == 0: continue
            
            # Insertar si no existe
            cursor.execute("IF NOT EXISTS (SELECT 1 FROM Alumnos WHERE DNI = ?) INSERT INTO Alumnos (NombreCompleto, DNI, CodigoMatricula, CorreoInstitucional, CorreoPersonal, Escuela, Facultad, Semestre) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", 
                           (dni, row.get('APELLIDOS Y NOMBRE'), dni, row.get('CODIGO DE MATRICULA'), row.get('CORREO INSTITUCIONAL'), row.get('CORREO PERSONAL'), row.get('ESCUELA'), row.get('FACULTAD'), row.get('SEMESTRE')))
            if cursor.rowcount > 0: insertados += 1
            
        conn.commit()
        conn.close()
        return jsonify({'status': 'success', 'msg': f'Se registraron {insertados} alumnos nuevos.'})
    except Exception as e:
        return jsonify({'status': 'error', 'msg': str(e)})
    


# ... (resto de tu código) ...

# --- NUEVA RUTA PARA GENERAR REPORTE EXCEL ---
@app.route('/admin/reporte_hoy')
def descargar_reporte():
    conn = get_db_connection()
    
    # Consulta: Trae todos los ingresos DE HOY con detalles
    sql = """
    SELECT 
        R.RegistroID as ID,
        A.NombreCompleto as Alumno,
        A.DNI,
        A.Escuela,
        R.Piso as Piso_Acceso,
        FORMAT(R.FechaHora, 'HH:mm:ss') as Hora_Ingreso,
        FORMAT(R.FechaHora, 'dd/MM/yyyy') as Fecha
    FROM RegistroIngresos R
    JOIN Alumnos A ON R.AlumnoID = A.AlumnoID
    WHERE CAST(R.FechaHora AS DATE) = CAST(GETDATE() AS DATE)
    ORDER BY R.FechaHora DESC
    """
    
    # Usamos Pandas para convertir SQL a Excel en 1 línea
    df = pd.read_sql(sql, conn)
    conn.close()

    # Crear el archivo en memoria (RAM) para no llenar tu disco duro
    output = io.BytesIO()
    # Requiere instalar: pip install xlsxwriter (Si falla, usa openpyxl que ya tienes)
    writer = pd.ExcelWriter(output, engine='openpyxl') 
    df.to_excel(writer, index=False, sheet_name='Ingresos_Hoy')
    writer.close()
    output.seek(0)

    # Enviar al navegador
    from flask import send_file
    return send_file(output, 
                     download_name=f"Reporte_Ingresos_{datetime.now().strftime('%Y-%m-%d')}.xlsx", 
                     as_attachment=True,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    @app.route('/admin/reporte_rango')
    def reporte_rango():
        # Recibimos las fechas desde la URL (ej: ?inicio=2026-02-01&fin=2026-02-05)
        fecha_inicio = request.args.get('inicio')
        fecha_fin = request.args.get('fin')

        if not fecha_inicio or not fecha_fin:
            return "Error: Debes seleccionar ambas fechas", 400

        conn = get_db_connection()
        
        # Consulta SQL filtrando por rango de fechas
        sql = """
        SELECT 
            R.RegistroID as ID,
            A.NombreCompleto as Alumno,
            A.DNI,
            A.Escuela,
            R.Piso as Piso_Acceso,
            FORMAT(R.FechaHora, 'HH:mm:ss') as Hora,
            FORMAT(R.FechaHora, 'dd/MM/yyyy') as Fecha
        FROM RegistroIngresos R
        JOIN Alumnos A ON R.AlumnoID = A.AlumnoID
        WHERE CAST(R.FechaHora AS DATE) >= ? 
        AND CAST(R.FechaHora AS DATE) <= ?
        ORDER BY R.FechaHora DESC
        """
        
        # Ejecutamos la consulta enviando las fechas
        df = pd.read_sql(sql, conn, params=(fecha_inicio, fecha_fin))
        conn.close()

        output = io.BytesIO()
        writer = pd.ExcelWriter(output, engine='openpyxl') 
        df.to_excel(writer, index=False, sheet_name='Reporte_Rango')
        writer.close()
        output.seek(0)

        from flask import send_file
        return send_file(output, 
                        download_name=f"Reporte_{fecha_inicio}_al_{fecha_fin}.xlsx", 
                        as_attachment=True,
                        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

if __name__ == '__main__':
    app.run(debug=True, host='0.0.0.0', port=5000)
import {
  Fragment,
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { CSSProperties, PointerEvent as ReactPointerEvent, ReactNode } from "react";
import { imageFileUrl, imagePreviewUrl } from "../../auth/api";
import * as poly from "./polygon";
import { inkOn, isTyping } from "../editor/look";
import { hasLayer, Icon } from "../../ui";
import Sep from "../Sep";
import type { Point, Ring } from "./polygon";
import {
  HIT,
  affordance,
  diamond,
  showVertices,
  toImageDistance,
  toScreen,
  type Rect,
} from "./overlay";

/** Холст с кадром и разметкой: зум, панорама, рисование, перенос, правка.
 *
 * Один и тот же холст под редактором таски, просмотром датасета и редактором
 * видео — иначе зум, обводка выделения и ловушки перетаскивания разъезжаются
 * по копиям. Всё перетаскивание идёт только через pointer-события холста:
 * нативный drag браузера подавляется, иначе объект уезжает призраком и
 * залипает на курсоре.
 *
 * **Разметка рисуется одним SVG поверх кадра и вне его трансформа.** Внутри
 * трансформа толщины приходилось делить на масштаб, и на зуме 12 рамка
 * становилась 0.167px, а якорь 0.83px со смещением в полпикселя — величины,
 * которые браузер округляет каждую грань по-своему. Слой подписей и слой
 * полуавтомата ушли отсюда раньше и по той же причине; теперь ушло всё.
 * Арифметика слоя — в `overlay.ts`, и она закрыта числами.
 */

export interface CanvasBox {
  class_index: number;
  x: number;
  y: number;
  w: number;
  h: number;
}

/** Объект разметки: бокс или полигон.
 *
 * У полигона `parts` — его кольца, а `x/y/w/h` — охватывающая рамка по всем
 * частям сразу. Рамка заполнена всегда, и это не избыточность: по ней стоит
 * подпись класса, по ней же считает выгрузка боксами, и всё, что умеет только
 * прямоугольники, продолжает работать, не зная о контурах.
 */
export interface CanvasShape extends CanvasBox {
  kind?: "bbox" | "polygon";
  parts?: Ring[];
  /** Номер рамки в базе. Холсту он не нужен, но переносится вместе с рамкой:
   *  по нему сервер сохраняет автора нетронутой рамки агента. */
  id?: string;
  /** model — фигура от полуавтомата или агента, пока её не правили руками. */
  source?: "human" | "model";
  /** Рамка агента ждёт проверки: знак агента в ярлыке. */
  pending?: boolean;
  /** Уверенность агента — в ярлык непроверенной рамки. */
  conf?: number | null;
}

/** Находка разведки поверх кадра: информация, не разметка. */
export interface CanvasGhost {
  x: number;
  y: number;
  w: number;
  h: number;
  name: string;
  color: string;
  conf: number;
}

type Drag =
  | { kind: "new"; i: number; x0: number; y0: number }
  // Перенос объекта или одной его части — решает тумблер «части по отдельности».
  | { kind: "move"; i: number; part: number | null; dx: number; dy: number }
  | { kind: "resize"; i: number; corner: string }
  // Вершина контура: тянут одну точку, остальные стоят.
  | { kind: "vertex"; i: number; part: number; vertex: number; dx: number; dy: number }
  | { kind: "pan"; px: number; py: number; ox: number; oy: number }
  // Выделение области под подсказку модели — объектом оно ещё не становится.
  | { kind: "lasso"; x0: number; y0: number }
  // В полуавтомате Shift значит и точку, и панораму: клик без движения —
  // точка, протяжка — панорама. Развести их можно только по факту движения.
  | { kind: "maybe"; px: number; py: number; ox: number; oy: number;
      ix: number; iy: number; shift: boolean };

export interface CanvasHandle {
  zoomBy(factor: number): void;
  fit(): void;
  /** Объект не виден целиком — сдвинуть вид так, чтобы он встал в центр свободного места; зум прежний. */
  reveal(box: { x: number; y: number; w: number; h: number }): void;
  /** Замкнуть рисуемый контур, если точек уже хватает. */
  closePolygon(): void;
  /** Бросить рисуемый контур целиком. */
  cancelPolygon(): void;
  /** Убрать последнюю поставленную точку. */
  undoPoint(): void;
  /** Рисуется ли сейчас контур — по этому редактор решает, чей Escape. */
  drawing(): boolean;
}

/** Подсказка для модели: где объект (label 1) и где его точно нет (label 0). */
export interface CanvasPoint {
  x: number;
  y: number;
  label: number;
}

/** Ещё не закреплённая детекция: контур того, что модель сочла объектом. */
export interface CanvasPreview {
  x: number;
  y: number;
  w: number;
  h: number;
  /** Куски маски. Рамка охватывает их все, обводка обязана показывать столько же. */
  polygons?: [number, number][][];
  color: string;
}

/** Уверенность в ярлыке: «0,93». */
export const fmtConf = (c: number) => c.toFixed(2).replace(".", ",");

const MIN_BOX = 3;
const MAX_ZOOM = 12;
// Меньше вписанного — чтобы ужать кадр и увидеть его с полями, например под плавающими панелями
const MIN_ZOOM = 0.2;
// Превью — 1280 px; примерно с двукратного оно мылится, тогда тянем оригинал.
const HIRES_AT = 2;
// Якоря — только углы; сторона тянется целиком, полосой вдоль неё. Углы лежат поверх сторон.
const CORNERS = ["tl", "tr", "bl", "br"];
const SIDES = ["t", "r", "b", "l"];
// Радиус ромба вершины в экранных пикселях. Ромб той же ширины, что квадратный
// якорь, «весит» меньше: у него на угол приходится вдвое меньше площади.
const VERTEX_R = 7;
// Зона захвата вершины — шире видимого ромба
const VERTEX_HIT = 13;
// Подпись видна всегда, если меньшая сторона рамки на экране не меньше этого
const LABEL_AT = 40;

function clampBox(b: CanvasBox, w: number, h: number): CanvasBox {
  // За границей кадра бокс даст координату вне [0,1] при экспорте — ровно ту,
  // которую импорт отбраковывает.
  let { x, y, w: bw, h: bh } = b;
  if (bw < 0) { x += bw; bw = -bw; }
  if (bh < 0) { y += bh; bh = -bh; }
  const x2 = Math.min(x + bw, w);
  const y2 = Math.min(y + bh, h);
  x = Math.max(0, Math.min(x, w));
  y = Math.max(0, Math.min(y, h));
  return { ...b, x, y, w: x2 - x, h: y2 - y };
}

/** Рамка объекта. У контура считается из точек: пока вершину тянут, поле
 *  `x/y/w/h` устарело, а подпись обязана ехать следом. */
function boundsOf(s: CanvasShape): CanvasBox {
  if (s.parts?.length) {
    const b = poly.bounds(s.parts);
    if (b) return { ...s, ...b };
  }
  return s;
}

function isPoly(s: CanvasShape): boolean {
  return !!s.parts?.length;
}

/** Кадр ролика на холсте.
 *
 * Разжатый кадр — не файл, грузить его неоткуда: он уже в памяти. Пока едет
 * следующий, на холсте остаётся предыдущий: гасить картинку на время разжатия
 * значило бы моргать при каждом шаге стрелкой.
 */
function BitmapView({
  bitmap, width, height, style, onPainted,
}: {
  bitmap: ImageBitmap | null;
  width: number;
  height: number;
  /** Вписывание в сцену — то же, что у картинки: по ширине и высоте места. */
  style: CSSProperties;
  onPainted: (bitmap: ImageBitmap | null) => void;
}) {
  const ref = useRef<HTMLCanvasElement>(null);

  useLayoutEffect(() => {
    const canvas = ref.current;
    if (!canvas || !bitmap) { onPainted(null); return; }
    // Холст всегда размером исходного кадра, а ступень качества растягивается
    // на него. Раньше холст брал размер картинки ступени, и на 480p кадр на
    // экране становился меньше (852×480 против 1920×1080) при том же «100%»
    // зума. Рамки считаются от размеров холста на экране, им всё равно.
    const w = width > 1 ? width : bitmap.width;
    const h = height > 1 ? height : bitmap.height;
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) { onPainted(null); return; }
    try {
      ctx.drawImage(bitmap, 0, 0, w, h);
      onPainted(bitmap);
    } catch {
      onPainted(null);
      // Картинку успели закрыть, пока мы до неё добирались: следующий кадр
      // приедет и перерисует. Ронять отрисовку из-за этого незачем.
    }
  }, [bitmap, width, height, onPainted]);

  // До первого кадра размер берётся у исходника: иначе холст встанет в свои
  // стандартные 300×150 и вся вёрстка дёрнется, когда приедет картинка.
  return (
    <canvas
      ref={ref}
      width={width}
      height={height}
      style={style}
    />
  );
}

const BoxCanvas = forwardRef<CanvasHandle, {
  /** Ключ картинки. Для изображения это его id, для кадра видео — номер кадра. */
  imageId: string;
  /** Ключ вида: зум и сдвиг сбрасываются, когда он меняется. Пусто — с каждой
   *  картинкой; редакторы дают свой, чтобы вид не прыгал при листании и проигрывании. */
  viewKey?: string;
  /** Готовый адрес картинки. Кадр видео приходит из декодера одним размером,
   *  и превью с оригиналом у него не различаются — значит адрес задаёт хозяин. */
  src?: string;
  /** Готовая картинка вместо адреса: кадр ролика, разжатый в браузере. Такой
   *  кадр не существует отдельным файлом, и грузить его неоткуда — он уже
   *  здесь, в памяти. Владеет им хозяин: холст только рисует. */
  bitmap?: ImageBitmap | null;
  fileName?: string;
  frameNotice?: ReactNode;
  width: number;
  height: number;
  boxes: CanvasShape[];
  labelOf: (classIndex: number) => { name: string; color: string };
  /** Приписка к подписи рамки через черту — агент, когда их на кадре несколько: «вагон», «YOLOE-РСМ». */
  captionOf?: (index: number) => string | undefined;
  /** Индексы объектов с открытым вопросом — пузырёк в правом верхнем углу (решение 29.10.2026). */
  asked?: Set<number>;
  /** Индексы объектов, которые рисуются прерывисто: объект на кадре есть, но
   *  заслонён, и в разметку этот кадр не пойдёт. */
  dashed?: Set<number>;
  /** Скрытые классы: в лайтбоксе гасят класс целиком. */
  hidden?: Set<number>;
  /** Скрытые объекты по номеру в списке: глаз в строке объекта редактора. */
  hiddenItems?: Set<number>;
  labels?: boolean;
  editable?: boolean;
  /** Картинка догоняет запрошенный кадр. Рисовать в это время нельзя: объект
   *  привязался бы к кадру, которого на экране не было. Курсор говорит об
   *  этом прямо — молчаливый отказ читался бы как поломка мыши. */
  waiting?: boolean;
  tool?: "select" | "box" | "polygon";
  /** Полуавтомат — не инструмент, а способ ввода поверх текущего: он меняет,
   *  чем объект рисуют, а не то, что получится. Включён вместе с `box` —
   *  закрепляется бокс, вместе с `polygon` — контур. */
  auto?: boolean;
  /** Вид полуавтомата: набор точек или выделение области. */
  autoMode?: "points" | "box";
  autoPoints?: CanvasPoint[];
  autoPreview?: CanvasPreview | null;
  activeClass?: number | null;
  selected?: number | null;
  /** Несколько выбранных полигонов одного класса. */
  multiSelected?: ReadonlySet<number>;
  /** Какая часть выбранного объекта выделена. Части одного объекта выделяются
   *  по отдельности: у разорванного вагона половины лежат в разных местах
   *  кадра, и подвинуть их вместе — не то же самое, что подвинуть каждую. */
  selectedPart?: number | null;
  /** Тумблер «двигать части по отдельности». Выключен — тянется весь объект;
   *  включён — только выделенная часть. Настройка живёт у редактора: она про
   *  привычку человека, а не про состояние холста. */
  splitParts?: boolean;
  /** Можно ли вообще двигать контуры. По умолчанию **нельзя**: контур правят
   *  по вершинам, а перенос целиком нужен редко и случается легко — достаточно
   *  промахнуться мимо вершины и повести мышь, и вся обводка уезжает с
   *  объекта, к которому её подгоняли. */
  canMovePoly?: boolean;
  grid?: boolean;
  /** Сколько пикселей по вертикали занято шапкой и лентой. */
  reserve?: number;
  onSelect?: (i: number | null, part?: number | null) => void;
  onMultiSelect?: (i: number) => void;
  onBoxes?: (next: CanvasShape[]) => void;
  onScale?: (s: number) => void;
  /** Правая кнопка на объекте — меню. `part` называет кольцо под курсором
   *  («убрать этот контур» относится к нему), `vertex` — вершину, если нажали
   *  прямо на неё. */
  onContext?: (
    i: number,
    clientX: number,
    clientY: number,
    at?: { part?: number; vertex?: number }
  ) => void;
  /** Замкнули контур. Холст отдаёт кольцо, а решает редактор: новый это
   *  объект или ещё одна часть выбранного. */
  onPolygon?: (ring: Ring) => void;
  /** Клик в полуавтомате. Смысл жеста решает редактор, холст только сообщает. */
  onAutoPoint?: (
    p: { x: number; y: number },
    opts: { shift: boolean; negative: boolean; onBox: number | null }
  ) => void;
  /** Находки разведки: щелчок выбирает, правки нет; правая кнопка — меню. */
  ghosts?: CanvasGhost[];
  ghostOn?: number | null;
  onGhost?: (i: number | null) => void;
  onGhostContext?: (i: number, clientX: number, clientY: number) => void;
  /** Область, выделенная в полуавтомате: подсказка-бокс для модели. */
  onAutoBox?: (b: { x: number; y: number; w: number; h: number }) => void;
  /** Клик без протяжки в режиме области — «закрепить показанное». */
  onAutoCommit?: () => void;
}>(function BoxCanvas(
  {
    imageId, viewKey, src, bitmap, fileName, frameNotice, width, height, boxes, labelOf, captionOf, asked, dashed, hidden, hiddenItems,
    labels = true, editable: canEdit = false, waiting = false, tool = "select", auto = false,
    autoMode = "points", autoPoints, autoPreview = null, activeClass = null,
    selected = null, multiSelected, selectedPart = null, splitParts = false, canMovePoly = false,
    grid = true, reserve = 210, onSelect, onMultiSelect, onBoxes,
    onScale, onContext, onPolygon, onAutoPoint, onAutoBox, onAutoCommit,
    ghosts, ghostOn = null, onGhost, onGhostContext,
  },
  ref
) {
  const imageSource = src || imagePreviewUrl(imageId);
  const request = useMemo(() => ({ id: imageId, src: imageSource, bitmap }), [imageId, imageSource, bitmap]);
  const imageRef = useRef<HTMLImageElement>(null);
  const [loadedImage, setLoadedImage] = useState<typeof request | null>(null);
  const [painted, setPainted] = useState<{ request: typeof request; bitmap: ImageBitmap } | null>(null);
  const onPainted = useCallback((next: ImageBitmap | null) => {
    setPainted((prev) => next ? (prev?.request === request && prev.bitmap === next ? prev : { request, bitmap: next }) : null);
  }, [request]);
  const frameReady = !waiting && (bitmap !== undefined
    ? !!bitmap && painted?.request === request && painted.bitmap === bitmap
    : loadedImage === request);
  const editable = canEdit && frameReady;

  useLayoutEffect(() => {
    if (bitmap !== undefined) return;
    const image = imageRef.current;
    if (!image) return;
    let live = true;
    const expected = new URL(imageSource, document.baseURI).href;
    const loaded = () => {
      if (!image.complete || !image.naturalWidth || image.currentSrc !== expected) return;
      void image.decode().then(() => {
        if (live && image.complete && image.naturalWidth && image.currentSrc === expected) {
          setLoadedImage(request);
        }
      }).catch(() => {});
    };
    const failed = () => { if (live) setLoadedImage(null); };
    image.addEventListener("load", loaded);
    image.addEventListener("error", failed);
    loaded(); // Из кеша load мог прийти раньше подписки.
    return () => {
      live = false;
      image.removeEventListener("load", loaded);
      image.removeEventListener("error", failed);
    };
  }, [request, imageSource, bitmap]);

  const [lasso, setLasso] = useState<CanvasBox | null>(null);
  const [view, setView] = useState({ s: 1, x: 0, y: 0 });
  const [hires, setHires] = useState(false);
  const [dragKind, setDragKind] = useState<Drag["kind"] | null>(null);
  // Угол или сторона, за которые тянут: курсор держит направление и вне якоря
  const [grip, setGrip] = useState<string | null>(null);
  const [shift, setShift] = useState(false);
  // Объект под курсором: его подпись проявляется в полную силу
  const [hot, setHot] = useState<number | null>(null);
  // Призрак под курсором — одно состояние на рамку и ярлык, они подсвечиваются вместе
  const [ghostHot, setGhostHot] = useState<number | null>(null);
  useEffect(() => { setGhostHot(null); }, [ghosts]);
  // Под Alt показываем ближайшее ребро и точку на нём до нажатия.
  const [alt, setAlt] = useState(false);
  const [pointer, setPointer] = useState<{ clientX: number; clientY: number } | null>(null);
  const pointerRef = useRef(pointer);
  // Контур, который рисуют прямо сейчас: точки уже поставлены, но кольцом он
  // ещё не стал. Живёт в холсте, а не у редактора: это состояние жеста.
  const [draft, setDraft] = useState<Ring>([]);
  // Куда тянется резинка от последней точки — чтобы будущее ребро было видно.
  const [ghost, setGhost] = useState<Point | null>(null);
  // Где кадр оказался на экране: разметка рисуется поверх, вне трансформа.
  const [rect, setRect] = useState<Rect>({ l: 0, t: 0, w: 0, h: 0 });

  const stageRef = useRef<HTMLDivElement>(null);
  const frameRef = useRef<HTMLDivElement>(null);
  const dragRef = useRef<Drag | null>(null);
  const lassoRef = useRef<CanvasBox | null>(null);
  const boxesRef = useRef(boxes);
  boxesRef.current = boxes;
  const draftRef = useRef(draft);
  draftRef.current = draft;
  // Точки, снятые Ctrl+Z посреди контура: повтор ставит их обратно. Ref — синхронно:
  // зажатая клавиша шлёт повторы быстрее отрисовки.
  const [undone, setUndone] = useState<Ring>([]);
  const undoneRef = useRef(undone);
  undoneRef.current = undone;
  const setPoints = useCallback((points: Ring, taken: Ring) => {
    draftRef.current = points;
    undoneRef.current = taken;
    setDraft(points);
    setUndone(taken);
  }, []);
  /** Снять последнюю точку контура — её вернёт повтор. */
  const takePoint = useCallback(() => {
    const d = draftRef.current;
    if (d.length) setPoints(d.slice(0, -1), [...undoneRef.current, d[d.length - 1]]);
  }, [setPoints]);
  /** Вернуть снятую точку. */
  const returnPoint = useCallback(() => {
    const u = undoneRef.current;
    if (u.length) setPoints([...draftRef.current, u[u.length - 1]], u.slice(0, -1));
  }, [setPoints]);

  const viewRef = useRef(view);
  viewRef.current = view;
  const geomRef = useRef({ rect, width, height });
  geomRef.current = { rect, width, height };
  const lastViewKey = useRef(viewKey ?? imageId);
  useEffect(() => {
    const key = viewKey ?? imageId;
    if (key !== lastViewKey.current) {
      lastViewKey.current = key;
      setView({ s: 1, x: 0, y: 0 });
      setHires(false);
    } else {
      // Вид остался, а полный размер у каждой картинки свой — просим его снова, если зум велик.
      setHires(viewRef.current.s >= HIRES_AT);
    }
  }, [imageId, viewKey]);

  // Сменился кадр или инструмент — недорисованный контур бросаем. Он привязан
  // к кадру, на котором его начали, и переезд на соседний сделал бы из него
  // разметку не того кадра.
  useEffect(() => { setPoints([], []); setGhost(null); }, [imageId, tool, setPoints]);

  useEffect(() => { onScale?.(view.s); }, [view.s, onScale]);

  // Кадр двигают ровно три вещи: зум с панорамой (трансформ), размеры сцены и
  // самой картинки (их ловит ResizeObserver) и потолок высоты `reserve`. Меряем
  // по ним, а не после каждой отрисовки. Прежний замер без зависимостей
  // зацикливался, хотя числа не менялись: пока на холсте висит отложенное
  // обновление низшего приоритета (setDraft из эффекта смены инструмента после
  // Enter), React пересчитывает состояние рамки от базового, а не от
  // показанного, — `prev` из функции-обновителя оказывается другим объектом,
  // холст не пропускает отрисовку, эффект снова ставит состояние, и так до
  // «Maximum update depth exceeded». Сравнение с допуском тут не помогло бы:
  // цикл держится не на дрожании чисел, а на самом «меряем после каждой».
  const [tick, bump] = useState(0);
  // Место под кадр внутри сцены, без её полей. По нему картинка вписывается
  // целиком — и уменьшением, и увеличением: одних max-width/max-height мало,
  // маленький кадр 320×240 так и стоял крохой посреди сцены в 1176 px, а
  // «Вписать» возвращало его к натуральному размеру.
  const [room, setRoom] = useState<{ w: number; h: number } | null>(null);
  useLayoutEffect(() => {
    const stage = stageRef.current;
    const frame = frameRef.current;
    if (!stage || !frame) return;
    const s = stage.getBoundingClientRect();
    const f = frame.getBoundingClientRect();
    const next = { l: f.left - s.left, t: f.top - s.top, w: f.width, h: f.height };
    setRect((prev) =>
      prev.l === next.l && prev.t === next.t && prev.w === next.w && prev.h === next.h
        ? prev
        : next
    );
  }, [view, tick, reserve, imageId, width, height, room]);

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    const ro = new ResizeObserver(() => {
      const cs = getComputedStyle(stage);
      const w = stage.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
      const h = stage.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
      setRoom((prev) => (prev && prev.w === w && prev.h === h ? prev : { w, h }));
      bump((n) => n + 1);
    });
    ro.observe(stage);
    // Изображение загружается позже сцены. Его рамка меняет размер, даже
    // когда размер сцены прежний: разметку нужно пересчитать сразу.
    if (frameRef.current) ro.observe(frameRef.current);
    return () => ro.disconnect();
  }, []);

  const zoomAt = useCallback((clientX: number, clientY: number, factor: number) => {
    const box = stageRef.current?.getBoundingClientRect();
    if (!box) return;
    // Точка под курсором остаётся на месте: иначе кадр уезжает из-под руки.
    const px = clientX - (box.left + box.width / 2);
    const py = clientY - (box.top + box.height / 2);
    setView((v) => {
      const s = Math.max(MIN_ZOOM, Math.min(v.s * factor, MAX_ZOOM));
      const k = s / v.s;
      if (s >= HIRES_AT) setHires(true);
      return { s, x: px - k * (px - v.x), y: py - k * (py - v.y) };
    });
  }, []);

  // Замкнуть контур: кольцом он становится здесь, а что с ним делать — решает
  // редактор. Меньше трёх точек не замыкается, и это единственное правило,
  // которое рисование знает про фигуру.
  const closeDraft = useCallback(() => {
    const d = draftRef.current;
    if (!poly.canClose(d)) return;
    setPoints([], []);
    setGhost(null);
    onPolygon?.(d);
  }, [onPolygon, setPoints]);

  /** Рамка и ярлык призрака ведут себя одинаково: щелчок выбирает, правая — меню. */
  const ghostHandlers = (k: number) => ({
    onPointerEnter: () => setGhostHot(k),
    onPointerLeave: () => setGhostHot((h) => (h === k ? null : h)),
    onPointerDown: (e: ReactPointerEvent) => {
      if (e.button !== 0 || e.shiftKey) return;
      e.preventDefault();
      e.stopPropagation();
      onSelect?.(null);
      onGhost?.(ghostOn === k ? null : k);
    },
    onContextMenu: (e: React.MouseEvent) => {
      e.preventDefault();
      e.stopPropagation();
      if (!onGhostContext) return;
      onSelect?.(null);
      onGhost?.(k);
      onGhostContext(k, e.clientX, e.clientY);
    },
  });

  useImperativeHandle(ref, () => ({
    zoomBy(factor: number) {
      const box = stageRef.current?.getBoundingClientRect();
      if (box) zoomAt(box.left + box.width / 2, box.top + box.height / 2, factor);
    },
    fit() { setView({ s: 1, x: 0, y: 0 }); },
    reveal(b) {
      const st = stageRef.current;
      const { rect: r, width: w, height: h } = geomRef.current;
      if (!st || !r.w || !r.h) return;
      const cs = getComputedStyle(st);
      // Свободное место — сцена без полей: поля и есть место под плавающие панели
      const l = parseFloat(cs.paddingLeft), t = parseFloat(cs.paddingTop);
      const rr = st.clientWidth - parseFloat(cs.paddingRight), bb = st.clientHeight - parseFloat(cs.paddingBottom);
      const [x0, y0] = toScreen(b.x, b.y, w, h, r);
      const [x1, y1] = toScreen(b.x + b.w, b.y + b.h, w, h, r);
      if (x0 >= l && y0 >= t && x1 <= rr && y1 <= bb) return;
      const dx = (l + rr) / 2 - (x0 + x1) / 2;
      const dy = (t + bb) / 2 - (y0 + y1) / 2;
      setView((v) => ({ ...v, x: v.x + dx, y: v.y + dy }));
    },
    closePolygon() { closeDraft(); },
    cancelPolygon() { setPoints([], []); setGhost(null); },
    undoPoint() { takePoint(); },
    drawing() { return draftRef.current.length > 0; },
  }), [zoomAt, closeDraft, setPoints, takePoint]);

  // Слушатель колеса — нативный и не пассивный: у React onWheel пассивный, а
  // без preventDefault браузер забирает Ctrl+колесо под свой зум страницы.
  // Поэтому колесо здесь зумит и без модификатора: сцене всё равно нечего
  // прокручивать, а привычка «Ctrl+колесо» продолжает работать.
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    function onWheel(e: WheelEvent) {
      if (!e.deltaY) return;
      e.preventDefault();
      zoomAt(e.clientX, e.clientY, e.deltaY < 0 ? 1.15 : 1 / 1.15);
    }
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [zoomAt]);

  const finish = useCallback(() => {
    const d = dragRef.current;
    dragRef.current = null;
    setDragKind(null);
    setPointer(pointerRef.current);
    if (d?.kind === "maybe") {
      // Мышь не сдвинулась — это был клик по кадру, а не панорама.
      onAutoPoint?.({ x: d.ix, y: d.iy }, { shift: d.shift, negative: false, onBox: null });
      return;
    }
    if (d?.kind === "lasso") {
      const b = lassoRef.current;
      lassoRef.current = null;
      setLasso(null);
      // Протяжка — новая подсказка модели, клик без протяжки — «закрепить».
      if (b && b.w >= MIN_BOX && b.h >= MIN_BOX) onAutoBox?.({ x: b.x, y: b.y, w: b.w, h: b.h });
      else onAutoCommit?.();
      return;
    }
    if (d?.kind !== "new") return;
    // Промах мышью — не объект.
    const b = boxesRef.current[d.i];
    if (!b || b.w < MIN_BOX || b.h < MIN_BOX) {
      onBoxes?.(boxesRef.current.filter((_, k) => k !== d.i));
      onSelect?.(null);
    }
  }, [onBoxes, onSelect, onAutoPoint, onAutoBox, onAutoCommit]);

  // Страховка от залипания: если pointerup потерялся (нативный drag, уход из
  // окна, Alt+Tab), объект иначе продолжает ехать за курсором.
  useEffect(() => {
    function stop() { if (dragRef.current) finish(); }
    function onShift(e: KeyboardEvent) {
      setShift(e.shiftKey);
      setAlt(e.altKey);
      if (e.altKey) setPointer(pointerRef.current);
    }
    function blur() {
      stop();
      setShift(false);
      setAlt(false);
      pointerRef.current = null;
      setPointer(null);
    }
    window.addEventListener("pointerup", stop);
    window.addEventListener("pointercancel", stop);
    window.addEventListener("blur", blur);
    window.addEventListener("keydown", onShift);
    window.addEventListener("keyup", onShift);
    return () => {
      window.removeEventListener("pointerup", stop);
      window.removeEventListener("pointercancel", stop);
      window.removeEventListener("blur", blur);
      window.removeEventListener("keydown", onShift);
      window.removeEventListener("keyup", onShift);
    };
  }, [finish]);

  // Клавиши рисования — пока контур не замкнут, и только тогда. Слушаем в
  // фазе перехвата и гасим событие: Escape у редактора значит «выйти», и
  // недорисованный контур обязан перехватить его раньше.
  useEffect(() => {
    if (!draft.length && !undone.length) return;
    function onKey(e: KeyboardEvent) {
      const mod = (e.ctrlKey || e.metaKey) && !e.altKey;
      const undoKey = mod && e.code === "KeyZ" && !e.shiftKey;
      const redoKey = mod && (e.code === "KeyY" || (e.code === "KeyZ" && e.shiftKey));
      if (!draftRef.current.length) {
        // Все точки сняты: повтор возвращает их, отмена идёт дальше — к шагам кадра,
        // и тогда снятые точки уже не вернуть, иначе повтор перескочил бы через неё.
        if (redoKey) {
          returnPoint();
          e.preventDefault();
          e.stopPropagation();
        } else if (undoKey) setPoints([], []);
        return;
      }
      if (e.shiftKey && (e.code === "Enter" || e.code === "NumpadEnter")) {
        if (hasLayer() || isTyping(e.target)) return;
        e.preventDefault();
        e.stopPropagation();
        return;
      }
      if (e.code === "Escape") { setPoints([], []); setGhost(null); }
      else if (e.code === "Enter" || e.code === "NumpadEnter") closeDraft();
      // Каждая поставленная точка — шаг: Ctrl+Z посреди контура снимает последнюю,
      // повтор возвращает. Шаги кадра, пока контур рисуется, не трогаем.
      else if (e.code === "Backspace" || e.code === "Delete" || undoKey) takePoint();
      else if (redoKey) returnPoint();
      else return;
      e.preventDefault();
      e.stopPropagation();
    }
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [draft.length, undone.length, closeDraft, setPoints, takePoint, returnPoint]);

  function inFrame(p: { x: number; y: number }): Point {
    return [Math.max(0, Math.min(p.x, width)), Math.max(0, Math.min(p.y, height))];
  }

  function toImage(e: { clientX: number; clientY: number }) {
    const box = frameRef.current!.getBoundingClientRect();
    return {
      x: ((e.clientX - box.left) / box.width) * width,
      y: ((e.clientY - box.top) / box.height) * height,
    };
  }

  function begin(e: ReactPointerEvent, d: Drag) {
    stageRef.current?.setPointerCapture(e.pointerId);
    dragRef.current = d;
    setDragKind(d.kind);
    setGrip(d.kind === "resize" ? d.corner : null);
  }

  // Порог попадания — всегда HIT экранных пикселей, сколько бы ни было зума.
  const grab = useMemo(
    () => toImageDistance(HIT, width, height, rect),
    [width, height, rect]
  );

  const drawingPolygon = editable && !auto && tool === "polygon" && activeClass !== null;
  // Режим рамки: мышь замечает только выбранный бокс — его тянут и двигают, — а по
  // остальным объектам и подписям протяжка рисует новый бокс, не выбирая их.
  const boxTool = editable && !auto && tool === "box";

  function addPoint(p: Point) {
    if (!draftRef.current.length) onSelect?.(null);
    // Клик по начальной точке — просьба замкнуть. Пока точек меньше трёх,
    // замыкать нечего, и клик просто не считается новой точкой: ставить
    // вторую поверх первой человек не хотел.
    if (poly.closesRing(draftRef.current, p, grab)) {
      if (poly.canClose(draftRef.current)) closeDraft();
      return;
    }
    // Новая точка обрывает повтор снятых — как новая правка в истории кадра.
    setPoints([...draftRef.current, p], []);
  }

  function insertionAt(e: { clientX: number; clientY: number }) {
    if (!editable || !onBoxes || drawingPolygon || draftRef.current.length || selected === null || (multiSelected?.size ?? 0) > 1) return null;
    const s0 = boxesRef.current[selected];
    if (!s0?.parts?.length || hidden?.has(s0.class_index) || hiddenItems?.has(selected)) return null;
    const p = toImage(e);
    const near = poly.nearestEdge(s0.parts, [p.x, p.y], splitParts ? selectedPart : null);
    if (!near) return null;
    const ring = s0.parts[near.part];
    const a = ring[near.edge], b = ring[(near.edge + 1) % ring.length];
    // Зона вставки постоянна на экране; у готовой вершины дубликат не нужен.
    const distance = (a: Point, b: Point) => Math.hypot(
      (a[0] - b[0]) * rect.w / width, (a[1] - b[1]) * rect.h / height
    );
    if (distance([p.x, p.y], near.at) > VERTEX_HIT ||
        distance(near.at, a) <= VERTEX_R || distance(near.at, b) <= VERTEX_R) return null;
    return { ...near, at: inFrame({ x: near.at[0], y: near.at[1] }), a, b };
  }

  const insertAt = alt && !dragKind && pointer ? insertionAt(pointer) : null;

  /** Клик пересчитывает попадание: подсказка могла смениться без pointermove. */
  function insertHere(e: ReactPointerEvent): void {
    const hit = insertionAt(e);
    if (!hit || selected === null) return;
    const s0 = boxesRef.current[selected];
    const parts = poly.insertVertex(s0.parts!, hit.part, hit.edge, hit.at);
    const next = [...boxesRef.current];
    next[selected] = { ...s0, parts, ...(poly.bounds(parts) || {}) };
    boxesRef.current = next;
    onBoxes?.(next);
    onSelect?.(selected, hit.part);
    const p = toImage(e);
    begin(e, { kind: "vertex", i: selected, part: hit.part, vertex: hit.edge + 1,
      dx: p.x - hit.at[0], dy: p.y - hit.at[1] });
  }

  function openContext(e: React.MouseEvent, i: number, at?: { part?: number; vertex?: number }) {
    if (!editable || !onContext || (auto && e.shiftKey)) return;
    e.preventDefault();
    e.stopPropagation();
    if (!multiSelected?.has(i)) onSelect?.(i, at?.part ?? null);
    onContext(i, e.clientX, e.clientY, at);
  }

  function openBodyContext(e: React.MouseEvent<SVGGeometryElement>) {
    if (!editable || !onContext || (auto && e.shiftKey)) return;
    // Браузер проверяет форму каждой части. Из перекрывающихся берём ту,
    // у которой меньше габариты, сохраняя порядок слоёв при равенстве.
    let hit = e.currentTarget;
    const area = (el: SVGGeometryElement) => {
      const { width, height } = el.getBBox();
      return width * height;
    };
    let smallest = area(hit);
    for (const el of document.elementsFromPoint(e.clientX, e.clientY)) {
      if (!(el instanceof SVGGeometryElement) || el.dataset.shape === undefined ||
          el.ownerSVGElement !== hit.ownerSVGElement || el === hit) continue;
      const size = area(el);
      if (size >= smallest) continue;
      smallest = size;
      hit = el;
    }
    openContext(e, Number(hit.dataset.shape),
      hit.dataset.part === undefined ? undefined : { part: Number(hit.dataset.part) });
  }

  function onStageDownCapture(e: ReactPointerEvent<HTMLDivElement>) {
    if (e.button !== 0 || !editable) return;
    if (!e.altKey && e.target instanceof Element && e.target.closest(".mag-cv-lb:not(.ghost)")) return;
    // Ловим точки до ручек объектов, разведки и полуавтомата.
    if (drawingPolygon && (e.altKey || !e.shiftKey)) {
      e.preventDefault();
      e.stopPropagation();
      addPoint(inFrame(toImage(e)));
    } else if (e.altKey) {
      e.preventDefault();
      e.stopPropagation();
      insertHere(e);
    }
  }

  function onStageDown(e: ReactPointerEvent<HTMLDivElement>) {
    // Shift плюс правая кнопка — «этого участка в объекте нет». Только в
    // режиме точек: в режиме области уточнять нечем, там работает рамка.
    if (e.button === 2 && auto && autoMode === "points" && editable && e.shiftKey) {
      e.preventDefault();
      onAutoPoint?.(toImage(e), { shift: true, negative: true, onBox: null });
      return;
    }
    if (e.button !== 0) return;
    // Гасим нативный drag и выделение текста: именно они рождают призрак.
    e.preventDefault();
    if (auto && editable) {
      if (autoMode === "box") {
        if (e.shiftKey) {
          begin(e, { kind: "pan", px: e.clientX, py: e.clientY, ox: view.x, oy: view.y });
          return;
        }
        const p = toImage(e);
        lassoRef.current = { class_index: -1, x: p.x, y: p.y, w: 0, h: 0 };
        setLasso(lassoRef.current);
        begin(e, { kind: "lasso", x0: p.x, y0: p.y });
        return;
      }
      const p = toImage(e);
      begin(e, {
        kind: "maybe", px: e.clientX, py: e.clientY, ox: view.x, oy: view.y,
        ix: p.x, iy: p.y, shift: e.shiftKey,
      });
      return;
    }
    if (e.shiftKey || !editable) {
      begin(e, { kind: "pan", px: e.clientX, py: e.clientY, ox: view.x, oy: view.y });
      return;
    }
    if (tool === "box" && activeClass !== null) {
      const p = toImage(e);
      const i = boxesRef.current.length;
      onBoxes?.([...boxesRef.current, { class_index: activeClass, x: p.x, y: p.y, w: 0, h: 0 }]);
      onSelect?.(i);
      begin(e, { kind: "new", i, x0: p.x, y0: p.y });
      return;
    }
    onSelect?.(null);
  }

  function onStageMove(e: ReactPointerEvent<HTMLDivElement>) {
    pointerRef.current = { clientX: e.clientX, clientY: e.clientY };
    if (e.altKey && !dragRef.current) setPointer(pointerRef.current);
    setAlt(e.altKey);
    setShift(e.shiftKey);
    // Превью и клик используют тот же упор в кадр, что и перенос вершины.
    if (draftRef.current.length && !dragRef.current) {
      setGhost(inFrame(toImage(e)));
    }
    const d = dragRef.current;
    if (!d) return;
    if (d.kind === "maybe") {
      if (Math.abs(e.clientX - d.px) < 3 && Math.abs(e.clientY - d.py) < 3) return;
      dragRef.current = { kind: "pan", px: d.px, py: d.py, ox: d.ox, oy: d.oy };
      setDragKind("pan");
      return;
    }
    if (d.kind === "lasso") {
      const p = toImage(e);
      const next = clampBox(
        { class_index: -1, x: d.x0, y: d.y0, w: p.x - d.x0, h: p.y - d.y0 }, width, height
      );
      lassoRef.current = next;
      setLasso(next);
      return;
    }
    if (d.kind === "pan") {
      setView((v) => ({
        ...v,
        x: d.ox + (e.clientX - d.px),
        y: d.oy + (e.clientY - d.py),
      }));
      return;
    }
    const p = toImage(e);
    const next = [...boxesRef.current];
    const b = next[d.i];
    if (!b) return;

    if (d.kind === "vertex") {
      const parts = poly.moveVertex(b.parts || [], d.part, d.vertex,
        inFrame({ x: p.x - d.dx, y: p.y - d.dy }));
      next[d.i] = { ...b, parts, ...(poly.bounds(parts) || {}) };
      onBoxes?.(next);
      return;
    }
    if (d.kind === "new") {
      next[d.i] = clampBox(
        { ...b, x: d.x0, y: d.y0, w: p.x - d.x0, h: p.y - d.y0 }, width, height
      ) as CanvasShape;
    } else if (d.kind === "move") {
      // Упираем позицию, а не режем размер: у края объект должен вставать,
      // а не сжиматься — размер человек уже подобрал.
      const whole = boundsOf(b);
      // Когда тянут одну часть, упор считается по её собственной рамке:
      // иначе часть вставала бы у края по чужому размеру.
      const box =
        d.part !== null && b.parts?.[d.part]
          ? poly.bounds([b.parts[d.part]]) || whole
          : whole;
      const x = Math.max(0, Math.min(p.x - d.dx, width - box.w));
      const y = Math.max(0, Math.min(p.y - d.dy, height - box.h));
      if (isPoly(b)) {
        const dx = x - box.x;
        const dy = y - box.y;
        const parts =
          d.part !== null
            ? b.parts!.map((ring, k) =>
                k === d.part ? poly.moveParts([ring], dx, dy)[0] : ring
              )
            // Весь объект — всеми частями: половина, оставшаяся на месте,
            // разорвала бы то, что человек считает одним.
            : poly.moveParts(b.parts!, dx, dy);
        next[d.i] = { ...b, parts, ...(poly.bounds(parts) || {}) };
      } else {
        next[d.i] = { ...b, x, y };
      }
    } else {
      // Рамкой тянут только бокс. У контура рамка — показание, а не орган
      // управления: тянуть её значило бы масштабировать все точки разом, а
      // правят контур по вершинам.
      let { x, y, w, h } = b;
      if (d.corner.includes("l")) { w += x - p.x; x = p.x; }
      if (d.corner.includes("r")) { w = p.x - x; }
      if (d.corner.includes("t")) { h += y - p.y; y = p.y; }
      if (d.corner.includes("b")) { h = p.y - y; }
      next[d.i] = clampBox({ ...b, x, y, w, h }, width, height) as CanvasShape;
    }
    onBoxes?.(next);
  }

  // Размер картинки «вписано». Потолок по высоте окна остаётся: пока сцена
  // не измерена, и там, где сцена растёт по содержимому, — он не даёт кадру
  // раздуть её за край. Размеров кадра нет (1×1 — заглушка) — старое правило.
  const fitK = room && width > 1 && height > 1 && room.w > 0 && room.h > 0
    ? Math.min(room.w / width, room.h / height, (window.innerHeight - reserve) / height)
    : null;
  const fitStyle = fitK && fitK > 0
    ? { width: width * fitK, height: height * fitK, maxWidth: "none" }
    : { maxHeight: `calc(100vh - ${reserve}px)` };

  const cursor = dragKind === "pan"
    ? "grabbing"
    : dragKind === "resize" && grip ? `rs-${grip}`
    : dragKind === "move" ? "move"
    : auto && editable ? "auto"
    : shift || (!editable && !waiting) ? "pan"
    : tool === "box" ? "box" : tool === "polygon" ? "draw" : "pick";

  const sx = useCallback(
    (x: number, y: number) => toScreen(x, y, width, height, rect),
    [width, height, rect]
  );

  /** Кольца объекта в экранных координатах, одной строкой пути. */
  function ringsPath(parts: Ring[]): string {
    return parts
      .map((ring) => {
        const head = sx(ring[0][0], ring[0][1]);
        const rest = ring.slice(1).map(([x, y]) => {
          const [px, py] = sx(x, y);
          return `L${px} ${py}`;
        });
        return `M${head[0]} ${head[1]}${rest.join("")}Z`;
      })
      .join("");
  }

  return (
    <div
      className={`mag-cv ${grid ? "grid" : ""} cur-${cursor}`}
      aria-busy={!frameReady}
      ref={stageRef}
      onPointerDownCapture={onStageDownCapture}
      onPointerDown={onStageDown}
      onPointerMove={onStageMove}
      onPointerLeave={() => { pointerRef.current = null; setPointer(null); setGhost(null); }}
      onPointerUp={finish}
      onContextMenu={(e) => e.preventDefault()}
    >
      <div
        className="mag-cv-canvas"
        style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.s})` }}
      >
        <div className="mag-cv-frame" ref={frameRef}>
          {bitmap !== undefined ? (
            <BitmapView
              bitmap={bitmap}
              onPainted={onPainted}
              width={width}
              height={height}
              style={fitStyle}
            />
          ) : (
            <img
              ref={imageRef}
              src={imageSource}
              alt={fileName || ""}
              draggable={false}
              style={fitStyle}
            />
          )}
          {/* Оригинал приезжает вторым слоем: подмена src дала бы моргание.
              У кадра видео второго размера нет — слой не нужен. */}
          {hires && !src && bitmap === undefined && (
            <img key={imageId} className="mag-cv-hires" src={imageFileUrl(imageId)} alt="" draggable={false} />
          )}
        </div>
      </div>

      {frameReady && frameNotice && (
        <div className="mag-cv-frame-notice" style={{ left: rect.l, top: rect.t, width: rect.w, height: rect.h }}>
          {frameNotice}
        </div>
      )}

      {/* Разметка целиком: объекты, якоря, вершины, подсказки модели. Слой не
          ловит события сам — их ловят только нарисованные в нём фигуры, иначе
          он забрал бы у сцены панораму. */}
      {frameReady && <><svg
        className={"mag-cv-layer" + (alt && editable ? " alt" : "")}
        width="100%"
        height="100%"
      >
        {/* Находки разведки ловят нажатия под разметкой: вершины и ручки объектов всегда сверху,
            иначе нажатие на вершину у рамки призрака уходило призраку и снимало выбор. Видно их
            рамки — над объектами, отдельным слоем ниже.
            Ловят щелчок всей площадью и полосой шире рамки, только в выборе: там, где призрак
            накрыт объектом, нажатие достаётся объекту. */}
        {ghosts?.map((g, k) => {
          const [gx, gy] = sx(g.x, g.y);
          const [gx2, gy2] = sx(g.x + g.w, g.y + g.h);
          const live = tool === "select" && !auto && !!onGhost;
          const geo = { x: gx, y: gy, width: Math.max(gx2 - gx, 0), height: Math.max(gy2 - gy, 0) };
          return (
            <rect key={`g${k}`} className="mag-cv-ghost-hit" style={{ pointerEvents: live ? "all" : "none" }} {...geo}
              {...ghostHandlers(k)} />
          );
        })}

        {(() => {
        let top: ReactNode = null;
        const shapes = boxes.map((s, i) => {
          if (hidden?.has(s.class_index) || hiddenItems?.has(i)) return null;
          const meta = labelOf(s.class_index);
          const on = i === selected;
          const box = boundsOf(s);
          const [px, py] = sx(box.x, box.y);
          const [px2, py2] = sx(box.x + box.w, box.y + box.h);
          const sw = px2 - px;
          const sh = py2 - py;
          const contour = isPoly(s);
          const cls =
            "mag-cv-sh" + (contour ? " poly" : "") + (on || multiSelected?.has(i) ? " on" : "") +
            (dashed?.has(i) ? " occluded" : "") + (s.pending ? " pending" : "");
          // Рамка одна и та же в покое и в выборе: объект не должен менять
          // форму от того, что на него нажали. Отличают его заливка и вес
          // линии, а не силуэт.
          const outline = contour
            ? ringsPath(s.parts!)
            : `M${px} ${py}H${px2}V${py2}H${px}Z`;
          const { sides } = affordance(sw, sh);
          const vertices =
            contour && on && editable && !drawingPolygon && !boxTool && (multiSelected?.size ?? 0) < 2 &&
            showVertices(s.parts!, width, height, rect);
          // В режиме рамки объект, кроме выбранного бокса, мышь не замечает: нажатие уходит холсту
          const inert = boxTool && (!on || contour);

          function down(e: ReactPointerEvent, part: number) {
            if (e.button !== 0) return;
            // При ручном рисовании Shift панорамирует и поверх объектов.
            if (tool === "polygon" && editable && !auto) return;
            if (editable && !auto && tool === "select" && (e.ctrlKey || e.metaKey) && contour && onMultiSelect) {
              e.preventDefault();
              e.stopPropagation();
              onMultiSelect(i);
              return;
            }
            if (!auto) onSelect?.(i, part);
            // В полуавтомате объект не таскают: Shift по нему — «доуточни вот
            // этот», обычный клик — начало нового. В режиме области событие
            // уходит на холст: рамку рисуют и поверх готовых объектов.
            if (auto && editable) {
              if (autoMode !== "points") return;
              e.preventDefault();
              e.stopPropagation();
              // Выбор меняем только при подхвате: иначе обычный клик забирал
              // бы выделение, а Delete удалял не то.
              if (e.shiftKey) onSelect?.(i, part);
              const p = toImage(e);
              onAutoPoint?.(p, { shift: e.shiftKey, negative: false, onBox: i });
              return;
            }
            // В просмотре объект только выбирается, а протяжка панорамит:
            // событие нарочно уходит дальше на холст.
            if (!editable || e.shiftKey) return;
            e.preventDefault();
            e.stopPropagation();
            // Контуры не двигаются, пока это не разрешили: промах мимо
            // вершины уводил бы всю обводку с объекта, к которому её
            // подгоняли. Выделение при этом уже случилось — клик не пропал.
            if (contour && !canMovePoly) return;
            const p = toImage(e);
            // За какую часть взялись, ту и тянем — если тумблер разрешает.
            // Иначе `part` нужен только меню, где «убрать этот контур»
            // относится именно к нему.
            const grip =
              splitParts && contour && s.parts![part] ? part : null;
            const from =
              grip !== null ? poly.bounds([s.parts![grip]]) || box : box;
            begin(e, { kind: "move", i, part: grip, dx: p.x - from.x, dy: p.y - from.y });
          }

          /** Угол или сторона: протяжка меняет рамку с этой стороны; Shift уходит холсту — панорама. */
          const gripOf = (corner: string) => ({
            onContextMenu: (e: React.MouseEvent) => openContext(e, i),
            onPointerDown: (e: ReactPointerEvent) => {
              if (e.button !== 0 || e.shiftKey) return;
              e.preventDefault();
              e.stopPropagation();
              begin(e, { kind: "resize", i, corner });
            },
          });

          // Ручки и вершины выбранного — в верхний слой: иначе их накрывает соседний объект
          const tools = (
            <>
              {/* Выбранный бокс: сторона тянется целиком — полосой HIT вдоль неё, у мелкого
                  её нет, иначе переносить было бы не за что; углы всегда и поверх сторон. */}
              {on && editable && !drawingPolygon && !contour && [
                ...(sides ? SIDES : []).map((side) => {
                  const across = side === "l" || side === "r";
                  const geo = across
                    ? { x: (side === "l" ? px : px2) - HIT / 2, y: py, width: HIT, height: Math.max(sh, 0) }
                    : { x: px, y: (side === "t" ? py : py2) - HIT / 2, width: Math.max(sw, 0), height: HIT };
                  return <rect key={side} className={`mag-cv-side ${side}`} {...geo} {...gripOf(side)} />;
                }),
                ...CORNERS.map((corner) => (
                  <rect key={corner} className={`mag-cv-h ${corner}`} {...gripOf(corner)}
                    x={(corner.includes("l") ? px : px2) - HIT / 2} y={(corner.includes("t") ? py : py2) - HIT / 2}
                    width={HIT} height={HIT} />
                )),
              ]}

              {/* Вершины контура — ромбы, тем же знаком, что ключи в дорожках
                  треков: «это поставил человек». Убрать вершину — правой
                  кнопкой: Alt занят вставкой, и один модификатор не может
                  значить и «добавить», и «убрать». */}
              {vertices && s.parts!.map((ring, part) =>
                ring.map(([vx, vy], vertex) => {
                  const [cx, cy] = sx(vx, vy);
                  const dim = splitParts && selectedPart !== null && part !== selectedPart;
                  // Ловит мышь прозрачный ромб побольше, видимый остаётся прежним: в мелкий не попасть
                  return (
                    <g key={`${part}-${vertex}`}>
                    <path
                      className="mag-cv-vhit"
                      d={diamond(cx, cy, VERTEX_HIT)}
                      onPointerDown={(e) => {
                        if (e.button !== 0 || e.shiftKey || e.altKey) return;
                        e.preventDefault();
                        e.stopPropagation();
                        onSelect?.(i, part);
                        // Взяли не в центр — вершина держит это смещение, а не прыгает под курсор
                        const at = toImage(e);
                        begin(e, { kind: "vertex", i, part, vertex, dx: at.x - vx, dy: at.y - vy });
                      }}
                      onContextMenu={(e) => {
                        // Правая по вершине — сразу убрать её; меню — только когда убрать нельзя (осталось минимум)
                        if (auto && e.shiftKey) return;
                        if (!editable || !onBoxes || ring.length <= poly.MIN_POINTS) { openContext(e, i, { part, vertex }); return; }
                        e.preventDefault();
                        e.stopPropagation();
                        const parts = poly.removeVertex(s.parts!, part, vertex);
                        onSelect?.(i, part);
                        onBoxes(boxesRef.current.map((b, k) => (k === i ? { ...b, parts, ...(poly.bounds(parts) || {}) } : b)));
                      }}
                    />
                    <path className={dim ? "mag-cv-v dim" : "mag-cv-v"} d={diamond(cx, cy, VERTEX_R)} />
                    </g>
                  );
                })
              )}

              {/* Alt подсвечивает ребро и точное место вставки на нём.
                  Нажатие начинает перенос новой вершины тем же жестом. */}
              {on && alt && insertAt && editable && (() => {
                const [cx, cy] = sx(insertAt.at[0], insertAt.at[1]);
                const [ax, ay] = sx(insertAt.a[0], insertAt.a[1]);
                const [bx, by] = sx(insertAt.b[0], insertAt.b[1]);
                return (
                  <>
                    <path
                      className="mag-cv-new-edge"
                      d={`M${ax} ${ay}L${cx} ${cy}L${bx} ${by}`}
                    />
                    <path className="mag-cv-new" d={diamond(cx, cy, 8)} />
                  </>
                );
              })()}
            </>
          );
          if (on) top = <g className={cls + " mag-cv-ov"} style={{ ["--bc" as string]: meta.color }}>{tools}</g>;
          return (
            <g key={i} className={cls + (hot === i ? " hot" : "")} style={{ ["--bc" as string]: meta.color }}
              onPointerEnter={() => setHot(i)} onPointerLeave={() => setHot((h) => (h === i ? null : h))}>
              {/* Тело: ловит клик и ничего не рисует. У контура это его форма,
                  причём **каждая часть своей фигурой** — по ней часть и
                  выделяется отдельно от соседних. У бокса — прямоугольник. */}
              {contour ? (
                s.parts!.map((_, part) => (
                  <path
                    key={part}
                    className={
                      "mag-cv-hit" +
                      (on && splitParts && part === selectedPart ? " part-on" : "")
                    }
                    d={ringsPath([s.parts![part]])}
                    data-shape={i}
                    data-part={part}
                    style={inert ? { pointerEvents: "none" } : undefined}
                    onPointerDown={(e) => down(e, part)}
                    onContextMenu={openBodyContext}
                  />
                ))
              ) : (
                <rect
                  className="mag-cv-hit"
                  x={px} y={py} width={Math.max(sw, 0)} height={Math.max(sh, 0)}
                  data-shape={i}
                  style={inert ? { pointerEvents: "none" } : undefined}
                  onPointerDown={(e) => down(e, 0)}
                  onContextMenu={openBodyContext}
                />
              )}
              {/* Габарит контура: пунктирная рамка по самым крайним точкам
                  объекта — всех его частей сразу. Сам контур при этом сплошной.
                  Так видно и точную форму, и место, которое объект занимает,
                  а у разорванного объекта — что половины принадлежат одному
                  целому, даже когда между ними полкадра. */}
              {contour && (
                <rect
                  className="mag-cv-cage"
                  x={px} y={py}
                  width={Math.max(sw, 0)} height={Math.max(sh, 0)}
                />
              )}
              {/* Двойная обводка: тёмная под цветной. Иначе рамка теряется то
                  на белом небе, то на чёрном вагоне. */}
              <path className="mag-cv-hull" d={outline} />
              <path className="mag-cv-line" d={outline} />
              {/* Выделенная часть обводится поверх общей линии: у объекта из
                  двух половин надо видеть, которую сейчас потянут. */}
              {contour && on && splitParts && selectedPart !== null &&
                s.parts![selectedPart] && (
                  <path
                    className="mag-cv-part"
                    d={ringsPath([s.parts![selectedPart]])}
                  />
                )}

            </g>
          );
        });
        // Видимые рамки разведки — над объектами; нажатия они ловят слоем под объектами
        const ghostFrames = ghosts?.map((g, k) => {
          const [gx, gy] = sx(g.x, g.y);
          const [gx2, gy2] = sx(g.x + g.w, g.y + g.h);
          return (
            <rect key={`gv${k}`} className={"mag-cv-ghost" + (ghostOn === k ? " on" : "") + (ghostHot === k ? " hot" : "")}
              style={{ ["--bc" as string]: g.color }}
              x={gx} y={gy} width={Math.max(gx2 - gx, 0)} height={Math.max(gy2 - gy, 0)} />
          );
        });
        if (selected !== null && shapes[selected]) shapes.push(...shapes.splice(selected, 1));
        return <>{shapes}{ghostFrames}{top}</>;
        })()}

        {/* Контур, который рисуют. Начальная точка выделена: в неё и целятся,
            чтобы замкнуть. */}
        {draft.length > 0 && (() => {
          // Черновик носит цвет своего класса, а не служебный жёлтый: человек
          // выбирает класс до того, как начнёт обводить, и должен видеть, что
          // обводит именно его. Отличает черновик от готового объекта пунктир
          // и открытый конец, а не чужой цвет.
          const meta = labelOf(activeClass ?? -1);
          const path =
            `M${sx(draft[0][0], draft[0][1]).join(" ")}` +
            draft.slice(1).map((p) => `L${sx(p[0], p[1]).join(" ")}`).join("") +
            (ghost ? `L${sx(ghost[0], ghost[1]).join(" ")}` : "");
          // Курсор подошёл к началу и точек уже хватает — начальная точка
          // растёт навстречу. Иначе «куда нажать, чтобы замкнуть» приходится
          // угадывать по памяти.
          const closing =
            !!ghost && poly.canClose(draft) && poly.closesRing(draft, ghost, grab);
          return (
            <g className="mag-cv-draft" style={{ ["--bc" as string]: meta.color }}>
              {/* Тёмной подложки у черновика нет. Под пунктиром она видна в
                  каждом промежутке, и линия читается как чередование цвета
                  класса с чёрным — то есть как два цвета вместо одного. */}
              <path className="mag-cv-line" d={path} />
              {ghost && !closing && (
                <path className="mag-cv-new" d={diamond(...sx(ghost[0], ghost[1]), VERTEX_R)} />
              )}
              {draft.map((p, k) => {
                const [cx, cy] = sx(p[0], p[1]);
                const first = k === 0;
                return (
                  <path
                    key={k}
                    className={
                      "mag-cv-v" + (first ? " first" : "") +
                      (first && closing ? " near" : "")
                    }
                    d={diamond(cx, cy, first ? (closing ? 12 : 9) : VERTEX_R)}
                  />
                );
              })}
            </g>
          );
        })()}

        {/* Выделение области под подсказку модели. */}
        {lasso && (
          <rect
            className="mag-cv-lasso"
            x={sx(lasso.x, lasso.y)[0]}
            y={sx(lasso.x, lasso.y)[1]}
            width={(lasso.w / width) * rect.w}
            height={(lasso.h / height) * rect.h}
          />
        )}

        {/* Предварительная детекция: контур того, что модель сочла объектом,
            и рамка вокруг. По одной рамке не понять, то ли она схватила. */}
        {autoPreview && (
          <g className="mag-cv-pre" style={{ ["--bc" as string]: autoPreview.color }}>
            <rect
              x={sx(autoPreview.x, autoPreview.y)[0]}
              y={sx(autoPreview.x, autoPreview.y)[1]}
              width={(autoPreview.w / width) * rect.w}
              height={(autoPreview.h / height) * rect.h}
            />
            {!!autoPreview.polygons?.length && (
              <path
                className="mag-cv-mask"
                d={ringsPath(autoPreview.polygons.filter((r) => r.length > 2) as Ring[])}
              />
            )}
          </g>
        )}

        {/* Точки-подсказки: сплошная — объект здесь, полая — здесь его нет. */}
        {autoPoints?.map((p, i) => {
          const [cx, cy] = sx(p.x, p.y);
          return (
            <circle
              key={i}
              className={p.label ? "mag-cv-pt" : "mag-cv-pt neg"}
              cx={cx} cy={cy} r={5}
            />
          );
        })}
      </svg>

      {/* Подписи — обычным текстом поверх сцены: в SVG он потребовал бы своей
          вёрстки плашки, а здесь она уже есть. */}
      {labels && (
        <div className="mag-cv-labels">
          {boxes.map((s, i) => {
            if (hidden?.has(s.class_index) || hiddenItems?.has(i)) return null;
            const meta = labelOf(s.class_index);
            const box = boundsOf(s);
            const [lx, py] = sx(box.x, box.y);
            const [rx, by] = sx(box.x + box.w, box.y + box.h);
            // У мелких подпись только под курсором и у выбранного: на плотном кадре они слипались.
            // Скрытая остаётся в разметке прозрачной — так она проявляется и гаснет плавно
            const off = Math.min(rx - lx, by - py) < LABEL_AT && i !== selected && i !== hot;
            return (
              <Fragment key={i}>
              {/* Пузырёк вопроса — и у мелкой рамки без подписи: вопрос важнее тесноты */}
              {asked?.has(i) && <span className="q-pin mag-cv-q" style={{ left: rx, top: py }}><Icon name="question" size={11} /></span>}
              <span
                aria-hidden={off || undefined}
                className={"mag-cv-lb" + (off ? " off" : "") + (i === selected ? " on" : "") +
                  (hot === i ? " hot" : "") + (inkOn(meta.color) === "dark" ? " ink-dark" : "")}
                style={{ left: lx, top: py, ["--bc" as string]: meta.color,
                  // В режиме рамки подпись чужого объекта нажатие не ловит: под ней рисуют
                  ...(boxTool && (i !== selected || isPoly(s)) ? { pointerEvents: "none" } : {}) }}
                onPointerEnter={() => setHot(i)}
                onPointerLeave={() => setHot((h) => (h === i ? null : h))}
                onContextMenu={(e) => openContext(e, i)}
                // Щелчок по подписи выбирает её рамку и не начинает рисование под ней
                onPointerDown={(e) => {
                  if (e.button !== 0) return;
                  e.preventDefault();
                  e.stopPropagation();
                  onSelect?.(i, null);
                }}
              >
                {/* Только на проверке: подтверждённый объект — уже решение человека, автор виден в панели объекта */}
                {s.pending && <span title="Агент, на проверке"><Icon name="bot" size={12} className="mag-cv-mark" /></span>}
                {meta.name || s.class_index}
                {captionOf?.(i) && <span className="mag-cv-ag"><Sep />{captionOf(i)}</span>}
                {s.pending && s.conf != null && <b className="mag-cv-conf">{fmtConf(s.conf)}</b>}
              </span>
              </Fragment>
            );
          })}
          {ghosts?.map((g, k) => {
            const [lx, py] = sx(g.x, g.y);
            return (
              <span key={`g${k}`} aria-hidden
                className={"mag-cv-lb ghost" + (ghostOn === k ? " on" : "") + (ghostHot === k ? " hot" : "") +
                  (inkOn(g.color) === "dark" ? " ink-dark" : "")}
                style={{ left: lx, top: py, ["--bc" as string]: g.color,
                  pointerEvents: tool === "select" && !auto && onGhost ? "auto" : "none" }}
                {...ghostHandlers(k)}>
                <i className="mag-cv-mark">◎</i>{g.name}<b className="mag-cv-conf">{fmtConf(g.conf)}</b>
              </span>
            );
          })}
        </div>
      )}
      </>}
    </div>
  );
});

export default BoxCanvas;
